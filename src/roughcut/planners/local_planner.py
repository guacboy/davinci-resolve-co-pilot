"""Planner that asks a language model on this computer about every part of a video."""

from concurrent.futures import ThreadPoolExecutor

from pydantic import ValidationError

from roughcut.errors import LocalModelError, PlanError
from roughcut.local_model import LocalModel
from roughcut.plan.blocks import segments_version
from roughcut.plan.layout import Layout
from roughcut.plan.patch import Footage, apply_edits
from roughcut.plan.scripts import VoiceoverRequest, place_voiceovers
from roughcut.plan.sounds import SfxRequest, place_sfx
from roughcut.planners.task import Answer, Part, answer_schema, fitting_sounds, instructions, video_parts
from roughcut.profiler.policy import policy_path
from roughcut.schemas.chunk_index import ChunkIndex
from roughcut.schemas.edit_plan import SCRIPT_TO_WRITE, Edit, EditPlan, Planner
from roughcut.schemas.style_policy import StylePolicy
from roughcut.style_guide import load_style_guide
from roughcut.video import Video

NAME = "local_model"
REASON = "local_model"
LONGEST_ANSWER = 1500  # tokens
AT_ONCE = 4  # parts of the video, about three times as fast as one by one


def ask_about(video: Video, index: ChunkIndex, draft: EditPlan, footage: Footage) -> tuple[str, list[tuple[Part, Answer]]]:
    """The name of the model and its answer to every part. Nothing is saved here, so a failed run changes nothing."""
    settings = video.config.local_planner
    if not settings:
        raise PlanError("config.yaml has no local_planner, see config.example.yaml")
    guide = load_style_guide(video.config.workspace_dir)
    library = fitting_sounds(video.sound_library("sfx").sounds)
    system = instructions(guide.text if guide else None, library)
    policy = policy_path(video.config.workspace_dir)
    parts = video_parts(index, draft, footage, StylePolicy.load(policy).aim if policy.exists() else None)
    print(f"asking the local model about {len(parts)} parts", flush=True)
    with LocalModel(settings.server, settings.model, settings.adapter, AT_ONCE) as model, ThreadPoolExecutor(AT_ONCE) as pool:
        def ask(part: Part) -> Answer:
            return _read(model.ask(system, part.question, answer_schema(part, library), LONGEST_ANSWER), part)

        answers = list(pool.map(ask, parts))
    return (settings.adapter or settings.model).stem, list(zip(parts, answers))


def _read(found: dict, part: Part) -> Answer:
    """The server should only allow answers that fit. An older one can ignore the schema.

    A sound that does not exist is named by the validator.
    """
    try:
        answer = Answer.model_validate(found)
    except ValidationError as error:
        raise LocalModelError(f"the local model gave an answer in another form: {error}") from error
    rows = [*answer.cut, *(sound.row for sound in answer.sfx), *answer.voiceovers]
    if any(not 1 <= row <= len(part.blocks) for row in rows):
        raise LocalModelError(f"the local model named a row that does not exist in {part.chapter}")
    return answer


def make_plan(draft: EditPlan, draft_name: str, model: str, answers: list[tuple[Part, Answer]], footage: Footage) -> EditPlan:
    """The draft without the rows the model cuts. What it places on footage that is cut is left out."""
    cut = {part.block(row).id for part, answer in answers for row in answer.cut}
    edits = [Edit(id=name, action="cut", reason=REASON) for name in footage.blocks if name in cut]
    keep = apply_edits(draft.keep, edits, footage)
    layout = Layout(keep)

    sounds = {}
    for part, answer in answers:
        for wanted in answer.sfx:
            block = part.block(wanted.row)
            seconds = min(wanted.seconds, max(block.end - block.anchor, 0.0))
            placed = place_sfx(SfxRequest(id=block.id, file=wanted.file, reason=REASON, seconds=round(seconds, 1)), layout, footage)
            if layout.position(placed.recording, placed.at) is not None:
                sounds[placed.id, placed.file, placed.at] = placed
    spoken = {part.block(row).id for part, answer in answers for row in answer.voiceovers} - cut
    requests = [
        VoiceoverRequest(id=name, place="over", purpose="other", text=SCRIPT_TO_WRITE) for name in footage.blocks if name in spoken
    ]
    voiceovers = [item for item in place_voiceovers(requests, layout, footage) if layout.position(item.recording, item.at) is not None]
    return draft.model_copy(update={
        "planner": Planner(name=NAME, model=model), "keep": keep, "edits": edits, "sfx": list(sounds.values()), "voiceovers": voiceovers,
        "padding": footage.padding, "draft": draft_name, "parent": draft_name, "segments_version": segments_version(footage.blocks.values()),
    })

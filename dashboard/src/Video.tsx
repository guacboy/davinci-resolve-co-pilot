import { useEffect, useId, useState } from "react";
import { api, message, type Box, type FolderReport, type ResolveState, type VideoForm, type VideoSettings } from "./api";
import { Action, FolderField, Note } from "./parts";
import { Webcam } from "./Webcam";

const EMPTY: VideoForm = { video_id: "", resolve_project_name: "", raw_footage_dir: "", voiceover_dir: "", final_video_dir: "", recording_order: [] };
const TYPING_MS = 500;

/** A name for files, from the name of the footage folder. */
const nameOf = (folder: string) =>
  (folder.split(/[\\/]/).filter(Boolean).at(-1) ?? "").normalize("NFD").replace(/\p{M}/gu, "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");

export function NewVideo({ onCreated }: { onCreated: (name: string) => void }) {
  return (
    <>
      <h1>New video</h1>
      <Settings start={EMPTY} label="Create video" save={async (form) => onCreated(await api.createVideo(form))} isNew />
    </>
  );
}

export function EditVideo({ name, onChanged }: { name: string; onChanged: () => void }) {
  const [settings, setSettings] = useState<VideoSettings | null>(null);
  const [problem, setProblem] = useState("");
  const [saves, setSaves] = useState(0);

  useEffect(() => {
    api.video(name).then(setSettings, (error) => setProblem(message(error)));
  }, [name]);

  const save = async (form: VideoForm) => {
    await api.saveVideo(name, form);
    setSaves(saves + 1);
    onChanged();
  };

  const keepWebcam = (webcam: Box) => {
    setSettings((before) => before && { ...before, webcam });
    onChanged();
  };

  return (
    <>
      <h1>{name}</h1>
      {problem && <Note kind="error">{problem}</Note>}
      {settings && (
        <>
          <Webcam key={saves} name={name} saved={settings.webcam} onSaved={keepWebcam} />
          <Settings start={settings.form} label="Save changes" save={save} />
          {saves > 0 && <Note kind="ok">Saved. If you changed the recordings, read the footage again before you go on.</Note>}
        </>
      )}
    </>
  );
}

function Settings({ start, label, save, isNew }: { start: VideoForm; label: string; save: (form: VideoForm) => Promise<void>; isNew?: boolean }) {
  const [form, setForm] = useState(start);
  const [hasOwnName, setOwnName] = useState(!isNew);
  const id = useId();
  const change = (values: Partial<VideoForm>) => setForm((before) => ({ ...before, ...values }));
  const changeFootage = (folder: string) =>
    change({ raw_footage_dir: folder, recording_order: [], ...(hasOwnName ? {} : { video_id: nameOf(folder) }) });

  return (
    <section>
      <h2>Settings</h2>
      <FolderField label="Raw footage" hint="The folder with the OBS recordings of this video." value={form.raw_footage_dir} onChange={changeFootage} />
      <Recordings folder={form.raw_footage_dir} order={form.recording_order} onOrder={(recording_order) => change({ recording_order })} />
      {isNew && (
        <div className="field">
          <label htmlFor={id}>Name</label>
          <span className="hint">Used for files and folders, and you cannot change it later.</span>
          <input
            id={id}
            value={form.video_id}
            spellCheck={false}
            onChange={(event) => {
              setOwnName(true);
              change({ video_id: event.target.value });
            }}
          />
        </div>
      )}
      <ResolveProject value={form.resolve_project_name} onChange={(resolve_project_name) => change({ resolve_project_name })} />
      <FolderField label="Voiceover (optional)" hint="Where you save the voiceovers for this video." value={form.voiceover_dir} onChange={(voiceover_dir) => change({ voiceover_dir })} />
      <FolderField label="Finished video (optional)" value={form.final_video_dir} onChange={(final_video_dir) => change({ final_video_dir })} />
      <Action primary label={label} busy="Saving..." run={() => save(form)} disabled={!form.video_id || !form.resolve_project_name || !form.raw_footage_dir} />
    </section>
  );
}

function ResolveProject({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  const [state, setState] = useState<ResolveState | null>(null);
  const id = useId();
  const look = async () => setState(await api.resolve());

  useEffect(() => {
    look().catch(() => {}); // the button shows the problem when the user asks again
  }, []);

  const names = state ? [...new Set([state.open_project, ...state.projects])].filter((name): name is string => !!name) : [];
  return (
    <div className="field">
      <label htmlFor={id}>Resolve project</label>
      <span className="hint">
        {state?.problem ?? (state ? "Choose from the list or type the exact name. Projects in other folders of Resolve are not listed." : "Asking Resolve...")}
      </span>
      <div className="row">
        <input id={id} list={`${id}-names`} value={value} spellCheck={false} onChange={(event) => onChange(event.target.value)} />
        <datalist id={`${id}-names`}>
          {names.map((name) => (
            <option key={name} value={name} />
          ))}
        </datalist>
        {state?.open_project && state.open_project !== value && (
          <button type="button" onClick={() => onChange(state.open_project ?? "")}>
            Use open project
          </button>
        )}
        <Action label="Ask Resolve again" busy="Asking..." run={look} />
      </div>
    </div>
  );
}

function Recordings({ folder, order, onOrder }: { folder: string; order: string[]; onOrder: (order: string[]) => void }) {
  const [report, setReport] = useState<FolderReport | null>(null);
  const [problem, setProblem] = useState("");
  const key = order.join("\n");

  useEffect(() => {
    if (!folder.trim()) {
      setReport(null);
      setProblem("");
      return;
    }
    let isCurrent = true; // an earlier, slower answer must not replace a newer one
    const timer = setTimeout(async () => {
      try {
        const answer = await api.recordings(folder, key ? key.split("\n") : []);
        if (isCurrent) {
          setReport(answer);
          setProblem("");
        }
      } catch (error) {
        if (isCurrent) {
          setReport(null);
          setProblem(message(error));
        }
      }
    }, TYPING_MS);
    return () => {
      isCurrent = false;
      clearTimeout(timer);
    };
  }, [folder, key]);

  if (problem) return <Note kind="error">{problem}</Note>;
  if (!report) return folder.trim() ? <p className="hint">Reading the recordings...</p> : null;

  const used = report.files.filter((file) => file.is_used).map((file) => file.name);
  const toggle = (name: string) => onOrder(used.includes(name) ? used.filter((other) => other !== name) : [...used, name]);
  const moveUp = (place: number) => onOrder(used.with(place - 1, used[place]).with(place, used[place - 1]));

  return (
    <div className="field">
      <table>
        <thead>
          <tr>
            <th>Use</th>
            <th>Recording, in playback order</th>
            <th>Length</th>
            <th>Rate</th>
            <th>Size</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {report.files.map((file, place) => (
            <tr key={file.name}>
              <td>
                <input type="checkbox" aria-label={`Use ${file.name}`} checked={file.is_used} disabled={file.is_used && used.length === 1} onChange={() => toggle(file.name)} />
              </td>
              <td>
                {file.name}
                {file.problem && <Note kind={file.is_used ? "error" : "warning"}>{file.problem}</Note>}
              </td>
              <td>{file.length}</td>
              <td>{file.rate}</td>
              <td>{file.size}</td>
              <td>
                {file.is_used && place > 0 && (
                  <button type="button" aria-label={`Move ${file.name} up`} onClick={() => moveUp(place)}>
                    Up
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {order.length > 0 && (
        <button type="button" onClick={() => onOrder([])}>
          Use all, sorted by date
        </button>
      )}
      {report.problems.map((text) => (
        <Note key={text} kind="error">
          {text}
        </Note>
      ))}
      {report.warnings.map((text) => (
        <Note key={text} kind="warning">
          {text}
        </Note>
      ))}
    </div>
  );
}

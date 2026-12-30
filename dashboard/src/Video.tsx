import { useEffect, useId, useState } from "react";
import { api, message, type Box, type FolderReport, type ResolveState, type VideoForm, type VideoSettings } from "./api";
import { Choice } from "./Choice";
import { forgetBrief } from "./Director";
import { Action, Confirm, FolderField, Label, Note } from "./parts";
import { Steps } from "./Steps";
import { Webcam } from "./Webcam";

const EMPTY: VideoForm = { video_id: "", resolve_project_name: "", raw_footage_dir: "", video_dir: "", voiceover_dir: "", final_video_dir: "", recording_order: [] };
const TYPING_MS = 500;

export function NewVideo({ onCreated }: { onCreated: (name: string) => void }) {
  return (
    <>
      <h1>New video</h1>
      <Settings start={EMPTY} label="Create video" save={async (form) => onCreated(await api.createVideo(form))} isNew />
    </>
  );
}

export function EditVideo({ name, onChanged, onDeleted }: { name: string; onChanged: () => void; onDeleted: () => void }) {
  const [tab, setTab] = useState<"steps" | "settings">("steps");
  const [settings, setSettings] = useState<VideoSettings | null>(null);
  const [problem, setProblem] = useState("");
  const [saves, setSaves] = useState(0);

  useEffect(() => {
    api.video(name).then(setSettings, (error) => setProblem(message(error)));
  }, [name]);

  const save = async (form: VideoForm) => {
    await api.saveVideo(name, form);
    setSettings((before) => before && { ...before, form });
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
        <div className="tabs" role="tablist">
          {(["steps", "settings"] as const).map((item) => (
            <button key={item} type="button" role="tab" aria-selected={tab === item} onClick={() => setTab(item)}>
              {item === "steps" ? "Steps" : "Settings"}
            </button>
          ))}
        </div>
      )}
      {settings && tab === "steps" && <Steps name={name} settings={settings} onOpenSettings={() => setTab("settings")} />}
      {settings && tab === "settings" && (
        <>
          <Webcam key={saves} name={name} saved={settings.webcam} onSaved={keepWebcam} />
          <Settings start={settings.form} label="Save changes" save={save} />
          {saves > 0 && <Note kind="ok">Saved. If you changed the recordings, read the footage again before you go on.</Note>}
        </>
      )}
      {(problem || tab === "settings") && <Delete name={name} onDeleted={onDeleted} />}
    </>
  );
}

function Delete({ name, onDeleted }: { name: string; onDeleted: () => void }) {
  const ask = async () => {
    const saved = await api.progress(name).then((progress) => progress.saved_edit, () => null);
    const loss = saved ? ` The program will no longer learn from your saved edit (${saved}).` : "";
    return `Delete ${name}? Its settings, transcripts, plans and project backups go to the Recycle Bin.${loss}`;
  };
  const run = async () => {
    await api.deleteVideo(name);
    forgetBrief(name);
    onDeleted();
  };
  return (
    <section>
      <h2>Delete this video</h2>
      <p className="hint">Your own folders and the Resolve project are not touched.</p>
      <Confirm label="Delete video" yes="Yes, delete it" ask={ask} run={run} />
    </section>
  );
}

function Settings({ start, label, save, isNew }: { start: VideoForm; label: string; save: (form: VideoForm) => Promise<void>; isNew?: boolean }) {
  const [form, setForm] = useState(start);
  const change = (values: Partial<VideoForm>) => setForm((before) => ({ ...before, ...values }));

  return (
    <section>
      <h2>Settings</h2>
      <FolderField label="Video folder" hint={`The main folder of this video. Claude's script is saved here as a Word file.${isNew ? " The video gets the name of this folder." : ""}`} isRequired={isNew} value={form.video_dir} onChange={(video_dir) => change({ video_dir })} />
      <FolderField label="Raw footage" hint="The folder with the OBS recordings of this video." isRequired value={form.raw_footage_dir} onChange={(raw_footage_dir) => change({ raw_footage_dir, recording_order: [] })} />
      <Recordings folder={form.raw_footage_dir} order={form.recording_order} onOrder={(recording_order) => change({ recording_order })} />
      <ResolveProject value={form.resolve_project_name} onChange={(resolve_project_name) => change({ resolve_project_name })} />
      <FolderField label="Voiceover" hint="Where you save the voiceovers for this video." value={form.voiceover_dir} onChange={(voiceover_dir) => change({ voiceover_dir })} />
      <FolderField label="Finished video" hint="Where you export the final video." value={form.final_video_dir} onChange={(final_video_dir) => change({ final_video_dir })} />
      <Action primary label={label} busy="Saving..." run={() => save(form)} disabled={(isNew && !form.video_dir) || !form.resolve_project_name || !form.raw_footage_dir} />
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
      <Label id={id} text="Resolve project" isRequired />
      <span className="hint">
        {state?.problem ?? (state ? "Choose from the list or type the exact name. Projects in other folders of Resolve are not listed." : "Asking Resolve...")}
      </span>
      <div className="row">
        <Choice id={id} value={value} names={names} onChange={onChange} />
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

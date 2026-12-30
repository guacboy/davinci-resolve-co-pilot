import { useCallback, useEffect, useState } from "react";
import { api, message, type Check, type Library } from "./api";
import { Action, FolderField, Note } from "./parts";

const EMPTY: Library = { sfx_dir: "", music_dir: "", png_dir: "", green_screen_dir: "" };
const STATES = { ok: "OK", warning: "Look", error: "Fix" };

/** Long enough to read that it worked. */
async function copy(text: string) {
  await navigator.clipboard.writeText(text);
  await new Promise((done) => setTimeout(done, 1500));
}

export function Setup() {
  const [checks, setChecks] = useState<Check[] | null>(null);
  const [problem, setProblem] = useState("");

  const check = useCallback(async () => {
    setChecks(null);
    setProblem("");
    try {
      setChecks(await api.checks());
    } catch (error) {
      setProblem(message(error));
    }
  }, []);

  useEffect(() => {
    void check();
  }, [check]);

  return (
    <>
      <h1>Setup</h1>
      <section>
        <div className="title">
          <h2>Check</h2>
          <button type="button" disabled={!checks && !problem} onClick={check}>
            Check again
          </button>
        </div>
        {problem && <Note kind="error">{problem}</Note>}
        {!checks && !problem && <p className="hint">Checking...</p>}
        <ul className="checks">
          {checks?.map((item) => (
            <li key={item.name}>
              <span className={`badge ${item.state}`}>{STATES[item.state]}</span>
              <div>
                <strong>{item.name}</strong>
                <p>{item.text}</p>
                {item.fix && <p className="hint">{item.fix}</p>}
                {item.to_copy && (
                  <>
                    <pre>{item.to_copy}</pre>
                    <Action label="Copy" busy="Copied" run={() => copy(item.to_copy)} />
                  </>
                )}
              </div>
            </li>
          ))}
        </ul>
      </section>
      <LibraryFolders onSaved={check} />
      <Shortcut />
    </>
  );
}

function LibraryFolders({ onSaved }: { onSaved: () => void }) {
  const [form, setForm] = useState<Library | null>(null);
  const [problem, setProblem] = useState("");
  const [isSaved, setSaved] = useState(false);

  useEffect(() => {
    api.library().then((library) => setForm(library ?? EMPTY), (error) => setProblem(message(error)));
  }, []);

  const field = (name: keyof Library, label: string) =>
    form && (
      <FolderField
        label={label}
        value={form[name]}
        onChange={(value) => {
          setForm({ ...form, [name]: value });
          setSaved(false);
        }}
      />
    );
  const save = async () => {
    if (!form) return;
    await api.saveLibrary(form);
    setSaved(true);
    onSaved();
  };

  return (
    <section>
      <h2>Library folders</h2>
      <p className="hint">All videos share these. Files are only read, never copied or changed.</p>
      {problem && <Note kind="error">{problem}</Note>}
      {field("sfx_dir", "Sound effects")}
      {field("music_dir", "Music")}
      {field("png_dir", "PNG images")}
      {field("green_screen_dir", "Green screen effects")}
      {form && <Action primary label="Save folders" busy="Saving..." run={save} />}
      {isSaved && <Note kind="ok">Saved. Restart Claude Desktop so it uses the new folders.</Note>}
    </section>
  );
}

function Shortcut() {
  const [isAdded, setAdded] = useState(false);
  const add = async () => {
    await api.addShortcut();
    setAdded(true);
  };
  return (
    <section>
      <h2>Desktop shortcut</h2>
      <p className="hint">Opens this window without a terminal.</p>
      <Action label="Add to desktop" busy="Adding..." run={add} />
      {isAdded && <Note kind="ok">Roughcut is on your desktop.</Note>}
    </section>
  );
}

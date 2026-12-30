import { useId, useState, type ReactNode } from "react";
import { api, message } from "./api";

export function Note({ kind, children }: { kind: "ok" | "warning" | "error"; children: ReactNode }) {
  return (
    <p className={`note ${kind}`} role={kind === "error" ? "alert" : "status"}>
      {children}
    </p>
  );
}

/** A button that cannot be pressed twice and shows what went wrong. */
export function Action({ label, busy, run, primary, disabled }: { label: string; busy?: string; run: () => Promise<void>; primary?: boolean; disabled?: boolean }) {
  const [isBusy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const press = async () => {
    setBusy(true);
    setProblem("");
    try {
      await run();
    } catch (error) {
      setProblem(message(error));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <button type="button" className={primary ? "primary" : ""} disabled={isBusy || disabled} onClick={press}>
        {isBusy ? (busy ?? label) : label}
      </button>
      {problem && <Note kind="error">{problem}</Note>}
    </>
  );
}

export function FolderField({ label, hint, value, onChange }: { label: string; hint?: string; value: string; onChange: (value: string) => void }) {
  const id = useId();
  const choose = async () => {
    const folder = await api.pickFolder(label, value);
    if (folder) onChange(folder);
  };
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      {hint && <span className="hint">{hint}</span>}
      <div className="row">
        <input id={id} value={value} spellCheck={false} onChange={(event) => onChange(event.target.value)} />
        <Action label="Choose..." busy="Choosing..." run={choose} />
      </div>
    </div>
  );
}

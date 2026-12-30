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

/** A button that asks before it does something. The question can depend on what is true right now, or throw when it cannot be done. */
export function Confirm({ label, yes, ask, run, primary, disabled }: { label: string; yes: string; ask: () => Promise<string>; run: () => Promise<void>; primary?: boolean; disabled?: boolean }) {
  const [question, setQuestion] = useState("");
  if (!question || disabled) return <Action primary={primary} label={label} busy="Checking..." disabled={disabled} run={async () => setQuestion(await ask())} />;
  const agree = async () => {
    await run();
    setQuestion("");
  };
  return (
    <div className="question" role="alertdialog" aria-label={label}>
      <p>{question}</p>
      <div className="row">
        <Action primary label={yes} busy="Working..." run={agree} />
        <button type="button" autoFocus onClick={() => setQuestion("")}>
          Cancel
        </button>
      </div>
    </div>
  );
}

export function Label({ id, text, isRequired }: { id: string; text: string; isRequired?: boolean }) {
  return (
    <label htmlFor={id}>
      {text}
      {isRequired && (
        <span className="required" title="Required" aria-hidden>
          {" "}*
        </span>
      )}
    </label>
  );
}

export function FolderField({ label, hint, value, isRequired, onChange }: { label: string; hint?: string; value: string; isRequired?: boolean; onChange: (value: string) => void }) {
  const id = useId();
  const choose = async () => {
    const folder = await api.pickFolder(label, value);
    if (folder) onChange(folder);
  };
  return (
    <div className="field">
      <Label id={id} text={label} isRequired={isRequired} />
      {hint && <span className="hint">{hint}</span>}
      <div className="row">
        <input id={id} aria-required={isRequired} value={value} spellCheck={false} onChange={(event) => onChange(event.target.value)} />
        <Action label="Choose..." busy="Choosing..." run={choose} />
      </div>
    </div>
  );
}

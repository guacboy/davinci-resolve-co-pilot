import { useId, useState } from "react";
import { copy } from "./api";
import { Action, Label } from "./parts";

type Brief = { goal: "direct" | "improve"; length: string; energy: string; story: string; cut: string; keep: string; hasScript: boolean; changes: string };

const EMPTY: Brief = { goal: "direct", length: "", energy: "Fast paced, but let funny moments breathe.", story: "", cut: "", keep: "", hasScript: true, changes: "" };
const WAIT = "Before you change anything, tell me your plan in a few sentences and wait for my OK.";
const keyOf = (name: string) => `brief:${name}`;

export const forgetBrief = (name: string) => localStorage.removeItem(keyOf(name));

function savedBrief(name: string): Brief {
  try {
    return { ...EMPTY, ...JSON.parse(localStorage.getItem(keyOf(name)) ?? "{}") };
  } catch {
    return EMPTY;
  }
}

function promptOf(videoId: string, brief: Brief): string {
  if (brief.goal === "improve")
    return [
      "/video-director\n",
      `Improve the newest plan of the video ${videoId}. Keep everything I do not mention as it is.`,
      "Change only this, with exact instructions through patch_plan:",
      `${brief.changes.trim()}\n`,
      "Start with read_cut, then look at the frames of the parts that are kept.",
      WAIT,
    ].join("\n");
  const line = (label: string, text: string) => (text.trim() ? [`${label}: ${text.trim()}`] : []);
  return [
    "/video-director\n",
    `Direct the video ${videoId}.`,
    `Length: ${brief.length.trim().replace(/\.+$/, "")}. It can be shorter or longer if that improves the video.`,
    ...line("Energy", brief.energy),
    ...line("Story", brief.story),
    ...line("Cut", brief.cut),
    ...line("Keep", brief.keep),
    brief.hasScript ? "Script: write a short intro, and voiceovers where they help. I will record them." : "Script: none. Do not write an intro or voiceovers.",
    "Look at the frames of every chapter first.",
    WAIT,
  ].join("\n");
}

export function Director({ name, videoId, plan }: { name: string; videoId: string; plan: string | null }) {
  const [brief, setBrief] = useState(() => savedBrief(name));
  const id = useId();
  const change = (values: Partial<Brief>) => {
    const next = { ...brief, ...values };
    setBrief(next);
    localStorage.setItem(keyOf(name), JSON.stringify(next));
  };
  const field = (key: "length" | "energy" | "story" | "cut" | "keep" | "changes", label: string, example: string, isRequired = false) => (
    <div className="field">
      <Label id={`${id}-${key}`} text={label} isRequired={isRequired} />
      <textarea id={`${id}-${key}`} rows={key === "changes" ? 5 : key === "length" ? 1 : 2} aria-required={isRequired} placeholder={example} value={brief[key]} onChange={(event) => change({ [key]: event.target.value })} />
    </div>
  );
  const isReady = !!(brief.goal === "direct" ? brief.length : brief.changes).trim();

  return (
    <>
      <div className="row choices">
        <label>
          <input type="radio" name={id} checked={brief.goal === "direct"} onChange={() => change({ goal: "direct" })} /> Direct the video
        </label>
        <label>
          <input type="radio" name={id} checked={brief.goal === "improve"} onChange={() => change({ goal: "improve" })} /> Improve the newest plan{plan && ` (${plan})`}
        </label>
      </div>
      {brief.goal === "direct" ? (
        <>
          {field("length", "Length", "about 8 minutes", true)}
          {field("energy", "Energy", "fast paced")}
          {field("story", "Story", "my progress in order, easy to follow for a new viewer")}
          {field("cut", "What to cut", "repeated mining, inventory sorting")}
          {field("keep", "What to keep", "big finds, fails and my reactions, with the setup they need")}
          <label className="check">
            <input type="checkbox" checked={brief.hasScript} onChange={(event) => change({ hasScript: event.target.checked })} /> Write a script for me to record
          </label>
        </>
      ) : (
        field("changes", "What to change", "Zooms: remove the ones that add nothing.\nMusic: calmer in the first minute.", true)
      )}
      {isReady && <pre className="prompt">{promptOf(videoId, brief)}</pre>}
      <Action primary label="Copy prompt" busy="Copied" disabled={!isReady} run={() => copy(promptOf(videoId, brief))} />
    </>
  );
}

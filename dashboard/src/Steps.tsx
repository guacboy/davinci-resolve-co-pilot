import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api, message, type Job, type Progress, type ResolveState, type Step, type VideoSettings } from "./api";
import { Director } from "./Director";
import { Action, Confirm, Note } from "./parts";

const POLL_MS = 1500;
const STEP_NAMES: Record<Step, string> = { read: "Read footage", build: "Build", finish: "Finish", diff: "Learn from edit" };
const CHANGES_RESOLVE: Step[] = ["build", "finish"];
const ENDINGS = { done: "Done.", failed: "This did not work. The last lines say why.", stopped: "Stopped." };
const FINISHED = / finished( \(\d+\))?$/;

export function Steps({ name, settings, onOpenSettings }: { name: string; settings: VideoSettings; onOpenSettings: () => void }) {
  const [progress, setProgress] = useState<Progress | null>(null);
  const [resolve, setResolve] = useState<ResolveState | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [problem, setProblem] = useState("");
  const mayReplace = useRef(false); // only what the question told the user
  const project = settings.form.resolve_project_name;
  const isRunning = job?.state === "running";

  const look = useCallback(async () => {
    try {
      setProgress(await api.progress(name));
      setProblem("");
    } catch (error) {
      setProblem(message(error));
    }
  }, [name]);
  const askResolve = useCallback(async () => {
    const state = await api.resolve();
    setResolve(state);
    return state;
  }, []);
  const poll = useCallback(async () => {
    try {
      setJob(await api.job(name));
    } catch (error) {
      setProblem(message(error));
    }
  }, [name]);

  useEffect(() => {
    void poll();
    const timer = setInterval(poll, POLL_MS);
    return () => clearInterval(timer);
  }, [poll]);
  useEffect(() => {
    // Also when a step ends or the user comes back from Claude or Resolve.
    if (isRunning) return;
    const refresh = () => {
      void look();
      askResolve().catch(() => {}); // the steps ask again and show the problem
    };
    refresh();
    window.addEventListener("focus", refresh);
    return () => window.removeEventListener("focus", refresh);
  }, [isRunning, look, askResolve]);

  const start = async (step: Step, replace = false) => {
    await api.startStep(name, step, replace);
    await poll();
  };
  /** Asks again, because the user can have opened something else since the page was drawn. */
  const openInResolve = async () => {
    const state = await askResolve();
    if (state.problem) throw new Error(state.problem);
    if (state.open_project !== project) throw new Error(`Open the project "${project}" in Resolve first. Open now: ${state.open_project ?? "nothing"}.`);
    return state;
  };
  const askBuild = async () => {
    await openInResolve();
    return `Build plan ${progress?.plan} as a new timeline in "${project}"? Your other timelines stay as they are.`;
  };
  const askFinish = async () => {
    const { open_timeline } = await openInResolve();
    if (!open_timeline) throw new Error("Open the timeline you edited in Resolve first.");
    if (FINISHED.test(open_timeline)) throw new Error(`"${open_timeline}" is already finished. Open the timeline you edited yourself.`);
    return `Add the zooms, music and subtitles to a copy of "${open_timeline}"?`;
  };
  const askLearn = async () => {
    const { open_timeline } = await openInResolve();
    if (!open_timeline) throw new Error("Open your final timeline in Resolve first.");
    const { saved_edit } = await api.progress(name); // it can be newer than the page
    mayReplace.current = !!saved_edit;
    const loss = saved_edit ? `This replaces the edit the program learns from now: ${saved_edit}. ` : "";
    return `${loss}Learn from "${open_timeline}", which is open in Resolve? Only say yes if it is your final edit.`;
  };

  const finished = resolve?.open_project === project && resolve.timelines.find((timeline) => timeline.startsWith(settings.form.video_id) && FINISHED.test(timeline));
  const isRead = progress?.footage === "ready" && !!progress.plan;
  const done = [!!settings.webcam, isRead, !!progress?.is_directed && isRead, !!finished, !!finished, !!progress?.saved_edit];
  const next = done.indexOf(false);
  const isBusyHere = isRunning && job.video === name;

  const card = (place: number, title: string, text: ReactNode, children?: ReactNode, step?: Step) => (
    <section key={title} className={`step ${place === next ? "next" : ""}`}>
      <div className="title">
        <h2>
          {place + 1}. {title}
        </h2>
        {progress && (done[place] ? <span className="badge ok">Done</span> : place === next && <span className="badge warning">Next</span>)}
      </div>
      <div className="hint">{text}</div>
      {children}
      {step && job?.video === name && (job.step === step || (step === "read" && job.step === "build")) && <Log job={job} />}
    </section>
  );

  return (
    <>
      {problem && <Note kind="error">{problem}</Note>}
      {isRunning && (
        <div className="running">
          <strong>
            {STEP_NAMES[job.step]} is running{isBusyHere ? "" : ` for ${job.video}`}...
          </strong>
          <Confirm label="Stop" yes="Yes, stop" ask={async () => (CHANGES_RESOLVE.includes(job.step) ? "Resolve is being changed. If you stop now, a half finished timeline can stay there for you to delete. Stop anyway?" : "Stop this step? You can start it again later.")} run={async () => { await api.stop(); await poll(); }} />
        </div>
      )}
      {progress?.problems.map((text) => (
        <Note key={text} kind="error">
          {text}
        </Note>
      ))}

      {card(0, "Set up", settings.webcam ? "Recordings and webcam are set." : "Show where your webcam is, so zooms on your face work.", <button type="button" onClick={onOpenSettings}>Open settings</button>)}
      {card(
        1,
        "Read footage",
        progress?.footage === "changed"
          ? "The recordings changed since they were read. Read them again."
          : "Finds what you say, silences and loud moments, then makes a draft without dead air. This takes a while for long recordings.",
        <div className="row">
          <Action primary={!isRead} label={isRead ? "Read again" : "Read footage"} busy="Starting..." disabled={isRunning} run={() => start("read")} />
          {isRead && <Confirm label={`Build plan ${progress.plan} in Resolve`} yes="Build" disabled={isRunning} ask={askBuild} run={() => start("build")} />}
        </div>,
        "read",
      )}
      {card(
        2,
        "Direct in Claude",
        `${progress?.plan ? `Newest plan: ${progress.plan}, ${progress.is_directed ? "directed by Claude" : "only a draft"}. ` : ""}Open "${project}" in Resolve, turn the DaVinci Resolve connector in Claude Desktop off, and paste this into a new chat.`,
        <Director name={name} videoId={settings.form.video_id} plan={progress?.plan ?? null} />,
      )}
      {card(
        3,
        "Your edit",
        "Adjust the timeline Claude built and keep its name. Delete the markers of zooms, music and subtitles you do not want. The red markers say where each part of the script belongs.",
        progress?.script ? (
          <>
            <p>{progress.script}</p>
            <Action label="Show script in folder" run={async () => void (await api.showScript(name))} />
          </>
        ) : (
          progress?.is_directed && <p className="hint">There is no script for this plan.</p>
        ),
      )}
      {card(
        4,
        "Finish",
        <>
          Adds the zooms, music and subtitles to a copy of the timeline that is open in Resolve. Save your project first.
          {resolve && <p>{resolve.problem ?? `Open now: ${resolve.open_timeline ?? "no timeline"} in ${resolve.open_project ?? "no project"}`}</p>}
        </>,
        <>
          {!settings.webcam && <Note kind="warning">Your webcam is not set yet, so zooms on your face cannot be added.</Note>}
          {finished && <p>Ready to review: {finished}</p>}
          <Confirm primary label="Finish" yes="Yes, finish it" disabled={isRunning || !isRead} ask={askFinish} run={() => start("finish")} />
        </>,
        "finish",
      )}
      {card(
        5,
        "Learn from edit",
        "When the video is done, open your final timeline in Resolve. The program compares it with the plan and keeps it as a training example.",
        <>
          {progress?.saved_edit && <Note kind="warning">Already saved: {progress.saved_edit}. Running this again replaces it.</Note>}
          <Confirm label="Learn from edit" yes="Yes, learn from it" disabled={isRunning || !isRead} ask={askLearn} run={() => start("diff", mayReplace.current)} />
        </>,
        "diff",
      )}
    </>
  );
}

function Log({ job }: { job: Job }) {
  const box = useRef<HTMLPreElement>(null);
  const isAtEnd = useRef(true); // a user who scrolled up wants to read
  useEffect(() => {
    if (isAtEnd.current) box.current?.scrollTo(0, box.current.scrollHeight);
  }, [job.lines.length]);
  const scrolled = () => {
    const { scrollTop, clientHeight, scrollHeight } = box.current!;
    isAtEnd.current = scrollTop + clientHeight > scrollHeight - 20;
  };
  return (
    <>
      <pre className="log" ref={box} onScroll={scrolled} tabIndex={0} aria-label={`Log of ${STEP_NAMES[job.step]}`}>
        {job.lines.join("\n") || "Starting..."}
      </pre>
      {job.state !== "running" && <Note kind={job.state === "done" ? "ok" : job.state === "failed" ? "error" : "warning"}>{ENDINGS[job.state]}</Note>}
    </>
  );
}

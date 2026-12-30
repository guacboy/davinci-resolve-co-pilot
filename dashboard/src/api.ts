export type Check = { name: string; state: "ok" | "warning" | "error"; text: string; fix: string; to_copy: string };
export type Library = { sfx_dir: string; music_dir: string; memes_dir: string; youtube_dir: string };
export type VideoEntry = { name: string; problem: string | null; has_webcam: boolean };
export type VideoForm = {
  video_id: string;
  resolve_project_name: string;
  raw_footage_dir: string;
  video_dir: string;
  voiceover_dir: string;
  final_video_dir: string;
  recording_order: string[];
};
export type Box = [number, number, number, number];
export type VideoSettings = { form: VideoForm; webcam: Box | null };
export type FileReport = { name: string; is_used: boolean; length: string; rate: string; size: string; problem: string | null };
export type FolderReport = { files: FileReport[]; problems: string[]; warnings: string[] };
export type ResolveState = { problem: string | null; open_project: string | null; open_timeline: string | null; timelines: string[]; projects: string[] };
export type Step = "read" | "build" | "finish" | "diff";
export type Job = { video: string; step: Step; state: "running" | "done" | "failed" | "stopped"; lines: string[] };
export type Progress = {
  footage: "missing" | "changed" | "ready";
  plan: string | null;
  is_directed: boolean;
  script: string | null;
  saved_edit: string | null;
  problems: string[];
};

async function send<T>(method: string, path: string, body?: unknown): Promise<T> {
  let answer: Response;
  try {
    answer = await fetch(`/api/${path}`, {
      method,
      headers: { "Content-Type": "application/json", "X-Roughcut": "1" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error("The dashboard has ended. Close this window and start it again.");
  }
  const content = await answer.json().catch(() => null);
  if (!answer.ok) throw new Error(content?.problem ?? content?.detail?.[0]?.msg?.replace("Value error, ", "") ?? `Something went wrong (${answer.status}).`);
  return content as T;
}

const video = (name: string) => `videos/${encodeURIComponent(name)}`;

export const api = {
  checks: () => send<Check[]>("GET", "checks"),
  resolve: () => send<ResolveState>("GET", "resolve"),
  library: () => send<Library | null>("GET", "library"),
  saveLibrary: (form: Library) => send<null>("PUT", "library", form),
  pickFolder: (title: string, start: string) => send<string | null>("POST", "folder", { title, start }),
  recordings: (folder: string, order: string[]) => send<FolderReport>("POST", "recordings", { folder, order }),
  addShortcut: () => send<null>("POST", "shortcut"),
  videos: () => send<VideoEntry[]>("GET", "videos"),
  video: (name: string) => send<VideoSettings>("GET", video(name)),
  createVideo: (form: VideoForm) => send<string>("POST", "videos", form),
  saveVideo: (name: string, form: VideoForm) => send<null>("PUT", video(name), form),
  deleteVideo: (name: string) => send<null>("DELETE", video(name)),
  progress: (name: string) => send<Progress>("GET", `${video(name)}/progress`),
  job: (name: string) => send<Job | null>("GET", `${video(name)}/job`),
  startStep: (name: string, step: Step, replace: boolean) => send<null>("POST", `${video(name)}/steps/${step}`, { replace }),
  stop: () => send<null>("DELETE", "job"),
  showScript: (name: string) => send<null>("POST", `${video(name)}/script`),
  findWebcam: (name: string) => send<Box | null>("POST", `${video(name)}/webcam/find`),
  saveWebcam: (name: string, box: Box) => send<null>("PUT", `${video(name)}/webcam`, { box }),
  stillUrl: (name: string, share: number) => `/api/${video(name)}/still?share=${share}`,
};

export const message = (error: unknown) => (error instanceof Error ? error.message : String(error));

/** Long enough to read that it worked. */
export async function copy(text: string) {
  await navigator.clipboard.writeText(text);
  await new Promise((done) => setTimeout(done, 1500));
}

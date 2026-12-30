import { StrictMode, useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, message, type VideoEntry } from "./api";
import { Note } from "./parts";
import { Setup } from "./Setup";
import "./style.css";
import { EditVideo, NewVideo } from "./Video";

type View = { page: "setup" | "new" } | { page: "video"; name: string };

// While this stays open, the server knows that somebody is here. It ends after the last window is closed.
new EventSource("/api/stay");

function App() {
  const [view, setView] = useState<View>({ page: "setup" });
  const [videos, setVideos] = useState<VideoEntry[]>([]);
  const [problem, setProblem] = useState("");

  const refresh = useCallback(async () => {
    try {
      setVideos(await api.videos());
      setProblem("");
    } catch (error) {
      setProblem(message(error));
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const link = (target: View, label: string, note = "") => {
    const isHere = JSON.stringify(target) === JSON.stringify(view);
    return (
      <button type="button" className="link" aria-current={isHere ? "page" : undefined} onClick={() => setView(target)}>
        {label}
        {note && <span className="hint">{note}</span>}
      </button>
    );
  };
  const noteOf = (video: VideoEntry) => (video.problem ? "settings need a fix" : video.has_webcam ? "" : "webcam not set");

  return (
    <>
      <nav>
        <p className="brand">Roughcut</p>
        {link({ page: "setup" }, "Setup")}
        {link({ page: "new" }, "+ New video")}
        <h2>Videos</h2>
        {problem && <Note kind="error">{problem}</Note>}
        {videos.length === 0 && !problem && <p className="hint">None yet.</p>}
        {videos.map((video) => (
          <div key={video.name}>{link({ page: "video", name: video.name }, video.name, noteOf(video))}</div>
        ))}
      </nav>
      <main>
        {view.page === "setup" && <Setup />}
        {view.page === "new" && (
          <NewVideo
            onCreated={(name) => {
              void refresh();
              setView({ page: "video", name });
            }}
          />
        )}
        {view.page === "video" && (
          <EditVideo
            key={view.name}
            name={view.name}
            onChanged={refresh}
            onDeleted={() => {
              void refresh();
              setView({ page: "new" });
            }}
          />
        )}
      </main>
    </>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);

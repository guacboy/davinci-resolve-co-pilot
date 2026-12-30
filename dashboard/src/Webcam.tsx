import { useRef, useState, type PointerEvent } from "react";
import { api, type Box } from "./api";
import { Action, Note } from "./parts";

const CORNER: Box = [75, 75, 100, 100];
const SMALLEST = 2; // percent
const MOMENTS = [0.5, 0.25, 0.75, 0.1, 0.9]; // shares of the longest recording
const EDGES = ["Left", "Top", "Right", "Bottom"];

const clamp = (value: number, low: number, high: number) => Math.min(Math.max(value, low), high);
const round = (value: number) => Math.round(value * 10) / 10;

export function Webcam({ name, saved, onSaved }: { name: string; saved: Box | null; onSaved: (box: Box) => void }) {
  const [box, setBox] = useState<Box | null>(saved);
  const [moment, setMoment] = useState(0);
  const [isBroken, setBroken] = useState(false);
  const [status, setStatus] = useState(saved ? "This is the saved box." : "");
  const picture = useRef<HTMLDivElement>(null);

  const find = async () => {
    const found = await api.findWebcam(name);
    setBox(found ?? CORNER);
    setStatus(found ? "Found it. Does the box fit?" : "No webcam was found. Drag the box over it yourself.");
  };
  const save = async () => {
    if (!box) return;
    await api.saveWebcam(name, box);
    setStatus("Saved.");
    onSaved(box);
  };

  /** Moves the whole box, or only the edges that are listed. */
  const drag = (event: PointerEvent<HTMLElement>, edges?: number[]) => {
    const frame = picture.current?.getBoundingClientRect();
    if (!box || !frame) return;
    event.preventDefault();
    event.stopPropagation();
    const target = event.currentTarget;
    const { clientX, clientY, pointerId } = event;
    target.setPointerCapture(pointerId);
    const move = (now: globalThis.PointerEvent) => {
      const by = [((now.clientX - clientX) / frame.width) * 100, ((now.clientY - clientY) / frame.height) * 100];
      setStatus("");
      setBox(edges ? resized(box, edges, by) : moved(box, by));
    };
    const stop = () => {
      target.removeEventListener("pointermove", move);
      target.removeEventListener("pointerup", stop);
      target.removeEventListener("pointercancel", stop);
    };
    target.addEventListener("pointermove", move);
    target.addEventListener("pointerup", stop);
    target.addEventListener("pointercancel", stop);
  };
  const type = (edge: number, value: number) => {
    if (!box || Number.isNaN(value)) return;
    setStatus("");
    setBox(resized(box, [edge], [value - box[edge], value - box[edge]]));
  };

  return (
    <section>
      <h2>Webcam</h2>
      <p className="hint">Zooms on your face need to know where it is. Once per video is enough.</p>
      {isBroken ? (
        <Note kind="error">No picture could be read. Check the recordings below.</Note>
      ) : (
        <div className="picture" ref={picture}>
          <img src={api.stillUrl(name, MOMENTS[moment])} alt="A moment of the recording" draggable={false} onError={() => setBroken(true)} />
          {box && (
            <div className="box" style={{ left: `${box[0]}%`, top: `${box[1]}%`, width: `${box[2] - box[0]}%`, height: `${box[3] - box[1]}%` }} onPointerDown={(event) => drag(event)}>
              {[[0, 1], [2, 1], [0, 3], [2, 3]].map((edges) => (
                <span key={edges.join()} className={`handle x${edges[0]} y${edges[1]}`} onPointerDown={(event) => drag(event, edges)} />
              ))}
            </div>
          )}
        </div>
      )}
      {box && (
        <div className="row numbers">
          {EDGES.map((edge, place) => (
            <label key={edge}>
              {edge} %
              <input type="number" min={0} max={100} step={0.1} value={box[place]} onChange={(event) => type(place, event.target.valueAsNumber)} />
            </label>
          ))}
        </div>
      )}
      <div className="row">
        {box && <Action primary label="It fits, save" busy="Saving..." run={save} />}
        <Action label={box ? "Find it again" : "Find my webcam"} busy="Looking..." run={find} />
        <button type="button" onClick={() => setMoment((moment + 1) % MOMENTS.length)}>
          Another moment
        </button>
      </div>
      {status && <Note kind="ok">{status}</Note>}
    </section>
  );
}

function moved(box: Box, [x, y]: number[]): Box {
  const right = clamp(x, -box[0], 100 - box[2]);
  const down = clamp(y, -box[1], 100 - box[3]);
  return [round(box[0] + right), round(box[1] + down), round(box[2] + right), round(box[3] + down)];
}

function resized(box: Box, edges: number[], by: number[]): Box {
  const next: Box = [...box];
  for (const edge of edges) {
    const isStart = edge < 2;
    const [low, high] = isStart ? [0, box[edge + 2] - SMALLEST] : [box[edge - 2] + SMALLEST, 100];
    next[edge] = round(clamp(box[edge] + by[edge % 2], low, high));
  }
  return next;
}

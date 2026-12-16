import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { CaptureUpdateAction, Excalidraw } from "@excalidraw/excalidraw";
import type { ExcalidrawElement } from "@excalidraw/excalidraw/element/types";
import type { ExcalidrawImperativeAPI } from "@excalidraw/excalidraw/types";
import "@excalidraw/excalidraw/index.css";
import type { PipecatClient } from "@pipecat-ai/client-js";
import {
  type BoardOp,
  BoardSequence,
  type FreezeReason,
  frozenBy,
  fromBoard,
  fromLearner,
  isBoardOp,
  isBoardSnapshot,
  isSessionLesson,
  isVoiceDevice,
  lastSignal,
  opElements,
  signalElements,
} from "./board";
import { boardLink, deviceId, type LinkState } from "./boardLink";
import { fetchLessons, type LessonEntry, lessonLabel, startLesson } from "./lessons";
import { LEARNER_COLOR, LearnerMarks } from "./marks";
import { StrokeLayer } from "./strokeLayer";
import { voiceClient } from "./voice";

declare global {
  interface Window {
    // Where server messages enter the board; tests drive and read the board through it.
    __tizzai?: {
      receive: (message: unknown) => void;
      api: ExcalidrawImperativeAPI;
      /** True once every board operation received so far has been drawn. */
      idle: () => boolean;
      /** Drops the board connection as a network failure would, for `ms`. */
      dropBoard: (ms: number) => void;
      /** Whether this device's microphone is live. */
      micLive: () => boolean;
    };
  }
}

export function App() {
  const device = useMemo(deviceId, []);
  const [api, setApi] = useState<ExcalidrawImperativeAPI | null>(null);
  const [status, setStatus] = useState("idle");
  const [lessons, setLessons] = useState<LessonEntry[]>([]);
  const [lesson, setLesson] = useState("");
  const [linkState, setLinkState] = useState<LinkState>("conectando");
  const [voiceDevice, setVoiceDevice] = useState<string | null | undefined>(undefined); // undefined: not heard yet
  // Why the board is frozen: the learner interrupted the tutor, or paused the lesson.
  const [frozen, setFrozen] = useState<FreezeReason | null>(null);
  const lastFreeze = useRef(0); // the seq of the last freeze taken
  const [running, setRunning] = useState<string | null>(null); // the lesson the session gives
  const [asking, setAsking] = useState(false); // whether to end the running session for another lesson
  const client = useRef<PipecatClient | null>(null);
  const link = useRef<ReturnType<typeof boardLink> | null>(null);
  const sequence = useRef(new BoardSequence());
  const marks = useRef(new LearnerMarks());
  const early = useRef<unknown[]>([]); // messages that came before the board was ready
  const svg = useRef<SVGSVGElement>(null);
  const layer = useRef<StrokeLayer | null>(null);
  // Board work is done one step after another: a live operation is drawn stroke by
  // stroke, a snapshot is applied at once. A snapshot makes the steps queued before
  // it moot: each step belongs to a generation, and a snapshot starts a new one.
  const queue = useRef<Promise<void>>(Promise.resolve());
  const queued = useRef(0);
  const generation = useRef(0);

  const releaseVoice = useCallback(async () => {
    const voice = client.current;
    client.current = null;
    voice?.tracks().local.audio?.stop();
    await voice?.disconnect();
  }, []);

  const enqueue = useCallback((step: () => Promise<void> | void) => {
    const mine = generation.current;
    queued.current += 1;
    queue.current = queue.current
      .then(() => (mine === generation.current ? step() : undefined))
      .catch((error) => console.error("board step failed", error))
      .finally(() => {
        queued.current -= 1;
      });
  }, []);

  const receive = useCallback(
    (message: unknown) => {
      const strokes = layer.current;
      if (!api || !strokes) {
        early.current.push(message);
        return;
      }
      // A freeze acts at once, ahead of the strokes still queued, which then appear
      // whole; an unfreeze waits its turn, unless a later freeze came first.
      const take = (op: BoardOp) => {
        if (op.op === "freeze") {
          lastFreeze.current = op.seq;
          strokes.freeze();
          setFrozen(op.reason);
        } else if (op.op === "unfreeze") {
          enqueue(() => {
            if (op.seq < lastFreeze.current) return;
            strokes.unfreeze();
            setFrozen(null);
          });
        } else {
          enqueue(() => draw(api, strokes, marks.current, op));
        }
      };
      if (isBoardSnapshot(message)) {
        // The server's board replaces ours, at once; what the learner has not sent yet stays.
        generation.current += 1;
        strokes.finish();
        const ops = sequence.current.reset(message);
        const replayed = ops.filter((op) => op.seq <= message.seq);
        const reason = frozenBy(replayed);
        if (reason) strokes.freeze();
        else strokes.unfreeze();
        lastFreeze.current = Math.max(0, ...replayed.filter((op) => op.op === "freeze").map((op) => op.seq));
        setFrozen(reason);
        enqueue(() => replay(api, strokes, marks.current, replayed));
        for (const op of ops.filter((op) => op.seq > message.seq)) take(op);
      } else if (isBoardOp(message)) {
        for (const op of sequence.current.receive(message)) take(op);
      } else if (isVoiceDevice(message)) {
        setVoiceDevice(message.device);
        // The voice moved to another device: let go of the microphone and speaker.
        // Not on "nobody": that can be the end of the previous session, arriving on
        // the board link after this device has started the new one.
        if (message.device && message.device !== device && client.current) void releaseVoice();
      } else if (isSessionLesson(message)) {
        // Every device's picker shows the lesson being given.
        setRunning(message.lesson);
        if (message.lesson) setLesson(message.lesson);
      }
    },
    [api, device, enqueue, releaseVoice],
  );

  const receiveRef = useRef(receive);
  receiveRef.current = receive;

  useEffect(() => {
    const board = boardLink({
      device,
      onMessage: (message) => receiveRef.current(message),
      onState: setLinkState,
    });
    link.current = board;
    return () => board.close();
  }, [device]);

  useEffect(() => {
    if (!api || !svg.current) return;
    const strokes = new StrokeLayer(api, svg.current);
    layer.current = strokes;
    const follow = () => strokes.followView();
    // The learner's finished marks go to the server, which puts them on every board.
    const sendMarks = (_: unknown, state: Parameters<LearnerMarks["changes"]>[1]) => {
      for (const message of marks.current.changes(api.getSceneElementsIncludingDeleted(), state)) {
        link.current?.send(message);
      }
    };
    const unsubscribe = [api.onScrollChange(follow), api.onChange(follow), api.onChange(sendMarks)];
    window.addEventListener("resize", follow);
    return () => {
      unsubscribe.forEach((u) => u());
      window.removeEventListener("resize", follow);
      layer.current = null;
    };
  }, [api]);

  useEffect(() => {
    if (!api || !layer.current) return;
    for (const message of early.current.splice(0)) receive(message);
    window.__tizzai = {
      receive,
      api,
      idle: () => queued.current === 0,
      dropBoard: (ms) => link.current?.drop(ms),
      micLive: () => client.current?.tracks().local.audio?.readyState === "live",
    };
  }, [api, receive]);

  useEffect(() => {
    fetchLessons()
      .then((listed) => {
        setLessons(listed);
        setLesson(listed.find((l) => l.problems.length === 0)?.id ?? "");
      })
      .catch(() => setStatus("error: no puedo listar las lecciones"));
  }, []);

  const takeVoice = async () => {
    // Starting from a click lets the browser play the tutor's voice.
    client.current = voiceClient({ device, onServerMessage: receive, onStatus: setStatus });
    setStatus("connecting");
    try {
      await client.current.connect();
    } catch (error) {
      setStatus(`error: ${String(error)}`);
    }
  };

  const start = async (confirm = false) => {
    try {
      const answer = await startLesson(lesson, confirm);
      if ("running" in answer) {
        setAsking(true);
        return;
      }
      if ("problems" in answer) {
        setStatus(`error: ${answer.problems.join("; ")}`);
        return;
      }
    } catch (error) {
      setStatus(`error: ${String(error)}`);
      return;
    }
    // The voice of an ended session, if this device had it, is let go before the new one.
    if (client.current) await releaseVoice();
    await takeVoice();
  };

  const pause = () => link.current?.send({ type: frozen === "pause" ? "resume" : "pause" });
  const confirmSwitch = () => {
    setAsking(false);
    void start(true);
  };

  const cancelSwitch = () => {
    setAsking(false);
    if (running) setLesson(running);
  };

  const voice =
    voiceDevice === undefined
      ? ""
      : voiceDevice === device
        ? "Tienes la voz"
        : voiceDevice
          ? "La voz está en otro dispositivo"
          : "Nadie tiene la voz";

  return (
    <div style={{ height: "100%", position: "relative" }}>
      <Excalidraw
        excalidrawAPI={setApi}
        initialData={{ appState: { viewBackgroundColor: "#ffffff", currentItemStrokeColor: LEARNER_COLOR } }}
        theme="light"
        UIOptions={{
          canvasActions: { loadScene: false, saveToActiveFile: false, export: false, saveAsImage: false },
          tools: { image: false },
        }}
      />
      <div
        style={{
          position: "absolute",
          right: 72,
          bottom: 16,
          zIndex: 10,
          display: "flex",
          gap: 8,
          alignItems: "center",
          fontFamily: "system-ui",
        }}
      >
        <span>
          Pizarra <span data-testid="board">{linkState}</span>
        </span>
        <span data-testid="voice">{voice}</span>
        <span data-testid="status">{status}</span>
        <span data-testid="frozen" data-reason={frozen ?? ""}>
          {frozen === "pause" ? "En pausa" : frozen === "interruption" ? "Te escucho" : ""}
        </span>
        {(voiceDevice || frozen === "pause") && (
          <button onClick={pause} data-testid="pause">
            {frozen === "pause" ? "Seguir" : "Pausa"}
          </button>
        )}
        <label>
          Lección{" "}
          <select value={lesson} onChange={(e) => setLesson(e.target.value)}>
            {lessons.map((l) => (
              <option key={`${l.private}-${l.id}`} value={l.id} disabled={l.problems.length > 0}>
                {lessonLabel(l)}
              </option>
            ))}
          </select>
        </label>
        {voiceDevice === device && lesson === running ? (
          <button onClick={releaseVoice}>Terminar</button>
        ) : voiceDevice && lesson === running ? (
          <button onClick={takeVoice} data-testid="take-voice">
            Usar este dispositivo para la voz
          </button>
        ) : (
          <button onClick={() => start()} data-testid="start" disabled={!lesson}>
            Empezar la lección
          </button>
        )}
      </div>
      {asking && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="switch-title"
          style={{
            position: "absolute",
            inset: 0,
            zIndex: 20,
            display: "grid",
            placeItems: "center",
            background: "rgba(0, 0, 0, 0.3)",
            fontFamily: "system-ui",
          }}
        >
          <div style={{ background: "#fff", padding: 24, borderRadius: 8, maxWidth: 360 }}>
            <h2 id="switch-title" style={{ marginTop: 0, fontSize: 20 }}>
              ¿Terminar la lección en curso?
            </h2>
            <p>La lección termina en todos los dispositivos y empieza la que has elegido.</p>
            <div style={{ display: "flex", gap: 8, justifyContent: "flex-end" }}>
              <button onClick={cancelSwitch} autoFocus>
                Cancelar
              </button>
              <button onClick={confirmSwitch}>Terminar y empezar</button>
            </div>
          </div>
        </div>
      )}
      <svg
        ref={svg}
        data-testid="stroke-layer"
        style={{ position: "absolute", inset: 0, width: "100%", height: "100%", pointerEvents: "none", zIndex: 2 }}
      />
      <audio id="tutor-voice" autoPlay />
    </div>
  );
}

/** Apply a snapshot at once, without drawing: the board's elements and its current signal. */
async function replay(
  api: ExcalidrawImperativeAPI,
  strokes: StrokeLayer,
  marks: LearnerMarks,
  ops: readonly BoardOp[],
) {
  const board = new Map<string, ExcalidrawElement>();
  for (const op of ops) {
    const { elements, changed, removed = [] } = opElements(op, (id) => board.get(id));
    for (const e of [...changed, ...elements]) board.set(e.id, e);
    for (const id of removed) board.delete(id);
  }
  // What the learner drew and the server does not have yet stays, and is sent again.
  const unsent = api.getSceneElements().filter((e) => !fromBoard(e) && !board.has(e.id));
  api.updateScene({ elements: [...board.values(), ...unsent], captureUpdate: CaptureUpdateAction.NEVER });
  marks.reset([...board.values()].filter(fromLearner));
  strokes.clearSignal();
  const signal = lastSignal(ops);
  const shape = signal && board.get(signal.shape_id);
  if (signal && shape) {
    await strokes.signal(signal.shape_id, signal.mark, signalElements(signal.shape_id, signal.mark, shape), false);
  }
}

/** Apply one live board operation: draw it on the stroke layer and commit it to the board. */
async function draw(api: ExcalidrawImperativeAPI, strokes: StrokeLayer, marks: LearnerMarks, op: BoardOp) {
  const onBoard = (id: string) => api.getSceneElements().find((e) => e.id === id);
  switch (op.op) {
    case "annotation-added": {
      // The learner's marks appear at once, with no stroke animation. On the device
      // that drew it, the server's copy replaces the local one, unless the learner
      // has changed it since (that newer version is on its way to the server).
      const all = api.getSceneElementsIncludingDeleted();
      const local = all.find((e) => e.id === op.element.id);
      if (local && local.version > op.element.version) return;
      marks.onBoard(op.element);
      api.updateScene({
        elements: local ? all.map((e) => (e.id === op.element.id ? op.element : e)) : [...all, op.element],
        captureUpdate: CaptureUpdateAction.NEVER,
      });
      return;
    }
    case "annotation-removed":
      marks.erased(op.id);
      api.updateScene({
        elements: api.getSceneElementsIncludingDeleted().filter((e) => e.id !== op.id),
        captureUpdate: CaptureUpdateAction.NEVER,
      });
      return;
    case "add-shape":
    case "connect":
    case "cross-out": {
      const { elements, changed } = opElements(op, onBoard);
      if (elements.length === 0) return;
      await bringIntoView(api, elements, strokes.frozen);
      await strokes.draw(strokeId(op), elements, changed);
      return;
    }
    case "signal": {
      const shape = onBoard(op.shape_id);
      if (!shape) return;
      const elements = signalElements(op.shape_id, op.mark, shape);
      await bringIntoView(api, [shape, ...elements], strokes.frozen);
      await strokes.signal(op.shape_id, op.mark, elements);
      return;
    }
    case "clear-signal":
      strokes.clearSignal();
      return;
    case "move-view": {
      const shape = onBoard(op.shape_id);
      if (shape) await moveView(api, [shape], strokes.frozen);
      return;
    }
    case "fit-board":
      await fitBoard(api, strokes.frozen);
      return;
  }
}

function strokeId(op: BoardOp): string {
  switch (op.op) {
    case "add-shape":
      return op.shape.id;
    case "connect":
      return op.arrow.id;
    case "cross-out":
      return `cross:${op.shape_id}`;
    default:
      return op.op;
  }
}

const MOVE_MS = 300;

/** When the drawing outgrows the screen, move the view to where the next stroke goes. */
async function bringIntoView(api: ExcalidrawImperativeAPI, elements: readonly ExcalidrawElement[], still = false) {
  const { scrollX, scrollY, zoom, width, height } = api.getAppState();
  const view = { left: -scrollX, top: -scrollY, right: -scrollX + width / zoom.value, bottom: -scrollY + height / zoom.value };
  const inside = elements.every(
    (e) => e.x >= view.left && e.y >= view.top && e.x + e.width <= view.right && e.y + e.height <= view.bottom,
  );
  if (!inside) await moveView(api, elements, still);
}

/** Bring elements into view, gliding there unless the board is frozen (`still`). */
async function moveView(api: ExcalidrawImperativeAPI, elements: readonly ExcalidrawElement[], still = false) {
  api.scrollToContent([...elements], { animate: !still, duration: MOVE_MS });
  if (!still) await new Promise((done) => setTimeout(done, MOVE_MS + 50));
}

/** The recap: move the view so that the whole board fits on screen, with a margin. */
async function fitBoard(api: ExcalidrawImperativeAPI, still = false) {
  api.scrollToContent([...api.getSceneElements()], {
    fitToViewport: true,
    viewportZoomFactor: 0.9,
    animate: !still,
    duration: MOVE_MS,
  });
  if (!still) await new Promise((done) => setTimeout(done, MOVE_MS + 50));
}

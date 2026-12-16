import { useCallback, useEffect, useRef, useState } from "react";
import { CaptureUpdateAction, Excalidraw } from "@excalidraw/excalidraw";
import type { ExcalidrawElement } from "@excalidraw/excalidraw/element/types";
import type { ExcalidrawImperativeAPI } from "@excalidraw/excalidraw/types";
import "@excalidraw/excalidraw/index.css";
import {
  type BoardOp,
  BoardSequence,
  type FreezeReason,
  frozenBy,
  fromBoard,
  fromLearner,
  isBoardOp,
  isBoardSnapshot,
  isCut,
  isSessionLesson,
  isVoiceLease,
  lastSignal,
  opElements,
  signalElements,
} from "./board";
import { claimPairing, me, type DeviceInfo } from "./identity";
import { fetchLessons, type LessonEntry, lessonLabel } from "./lessons";
import { isAttached, liveLink, type LinkState } from "./liveLink";
import { LEARNER_COLOR, LearnerMarks } from "./marks";
import { StrokeLayer } from "./strokeLayer";
import { tutorAudio, type Voice, type VoiceTransport, voiceClient } from "./voice";

declare global {
  interface Window {
    // Where server messages enter the board; tests drive and read the board through it.
    __tizzai?: {
      receive: (message: unknown) => void;
      api: ExcalidrawImperativeAPI;
      /** True once every board operation received so far has been drawn. */
      idle: () => boolean;
      /** Drops the live connection as a network failure would, for `ms`. */
      dropBoard: (ms: number) => void;
      /** Whether this device's microphone is live. */
      micLive: () => boolean;
      tutorAudio: () => number;
      voiceTransport: () => VoiceTransport | null;
      /** The paired device id. */
      readonly device: string;
      /** The measured offset from the client monotonic clock to the server protocol clock. */
      readonly clockOffset: number;
      /** Whether at least one clock-pong has fixed the offset. */
      readonly clockSettled: boolean;
      /** The server's protocol clock now, in seconds. */
      serverTime: () => number;
    };
  }
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function pairTokenFrom(raw: string): string {
  const value = raw.trim();
  if (!value) return "";
  try {
    if (value.includes("pair=") || /^[a-z]+:\/\//i.test(value) || value.startsWith("/") || value.startsWith("?")) {
      const url = new URL(value, location.origin);
      const token = url.searchParams.get("pair");
      if (token) return token;
    }
  } catch {
    // Not a URL; treat the text as the token itself.
  }
  return value.replace(/^\?pair=/, "");
}

function removePairParam() {
  const url = new URL(location.href);
  if (!url.searchParams.has("pair")) return;
  url.searchParams.delete("pair");
  history.replaceState(null, "", `${url.pathname}${url.search}${url.hash}`);
}

// React StrictMode runs mount effects twice in development; a one-time pairing
// token must only be claimed once, so the same URL token shares one request.
const autoClaims = new Map<string, Promise<DeviceInfo>>();
function claimFromLink(token: string): Promise<DeviceInfo> {
  let claim = autoClaims.get(token);
  if (!claim) {
    claim = claimPairing(token);
    autoClaims.set(token, claim);
  }
  return claim;
}

export function App() {
  const [paired, setPaired] = useState<DeviceInfo | null>(null);
  const [checking, setChecking] = useState(true);
  const [pairError, setPairError] = useState<string | null>(null);
  const [pairCode, setPairCode] = useState("");
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    let cancelled = false;
    const boot = async () => {
      const token = new URLSearchParams(location.search).get("pair");
      if (token) {
        try {
          const info = await claimFromLink(token);
          if (cancelled) return;
          removePairParam();
          setPaired(info);
        } catch (error) {
          if (cancelled) return;
          removePairParam();
          setPairError(`No se pudo emparejar: ${messageOf(error)}`);
          setPairCode(token);
        } finally {
          if (!cancelled) setChecking(false);
        }
        return;
      }
      try {
        const info = await me();
        if (!cancelled) setPaired(info);
      } catch (error) {
        if (!cancelled) setPairError(`No se pudo comprobar el dispositivo: ${messageOf(error)}`);
      } finally {
        if (!cancelled) setChecking(false);
      }
    };
    void boot();
    return () => {
      cancelled = true;
    };
  }, []);

  const connect = async (raw: string) => {
    const token = pairTokenFrom(raw);
    if (!token) {
      setPairError("Escribe el código de emparejamiento.");
      return;
    }
    setSubmitting(true);
    setPairError(null);
    try {
      const info = await claimPairing(token);
      setPaired(info);
      setPairCode("");
    } catch (error) {
      setPairError(`No se pudo emparejar: ${messageOf(error)}`);
    } finally {
      setSubmitting(false);
    }
  };

  const onUnauthorized = useCallback(() => {
    setPaired(null);
    setPairError("Este dispositivo ya no está emparejado. Vuelve a emparejarlo.");
  }, []);

  if (checking) {
    return (
      <main
        style={{
          height: "100%",
          display: "grid",
          placeItems: "center",
          fontFamily: "system-ui",
          color: "#1e1e1e",
        }}
      >
        <p>Comprobando el dispositivo…</p>
      </main>
    );
  }

  if (!paired) {
    return (
      <main
        data-testid="pairing"
        style={{
          height: "100%",
          display: "grid",
          placeItems: "center",
          background: "#f8f9fa",
          fontFamily: "system-ui",
          color: "#1e1e1e",
          padding: 24,
          boxSizing: "border-box",
        }}
      >
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void connect(pairCode);
          }}
          style={{
            width: "100%",
            maxWidth: 420,
            background: "#ffffff",
            border: "1px solid #dee2e6",
            borderRadius: 12,
            padding: 28,
            boxShadow: "0 2px 12px rgba(0, 0, 0, 0.06)",
            display: "flex",
            flexDirection: "column",
            gap: 12,
          }}
        >
          <h1 style={{ margin: 0, fontSize: 24 }}>Empareja este dispositivo</h1>
          <p style={{ margin: 0, lineHeight: 1.45 }}>
            Abre el enlace de emparejamiento o escribe el código que te ha dado el servidor.
          </p>
          <label htmlFor="pair-code" style={{ fontSize: 14, fontWeight: 600 }}>
            Código de emparejamiento
          </label>
          <input
            id="pair-code"
            data-testid="pair-code"
            value={pairCode}
            onChange={(event) => setPairCode(event.target.value)}
            placeholder="Código o enlace"
            autoComplete="off"
            autoFocus
            style={{
              padding: "10px 12px",
              fontSize: 16,
              border: "1px solid #adb5bd",
              borderRadius: 6,
            }}
          />
          {pairError && (
            <p role="alert" data-testid="pair-error" style={{ margin: 0, color: "#c92a2a" }}>
              {pairError}
            </p>
          )}
          <button
            type="submit"
            data-testid="pair-submit"
            disabled={submitting}
            style={{
              padding: "10px 16px",
              fontSize: 16,
              fontWeight: 600,
              color: "#ffffff",
              background: submitting ? "#868e96" : "#1971c2",
              border: "none",
              borderRadius: 6,
              cursor: submitting ? "default" : "pointer",
            }}
          >
            {submitting ? "Emparejando…" : "Emparejar"}
          </button>
        </form>
      </main>
    );
  }

  return <Board paired={paired} onUnauthorized={onUnauthorized} />;
}

function Board({ paired, onUnauthorized }: { paired: DeviceInfo; onUnauthorized: () => void }) {
  const canAnnotate = paired.capabilities.includes("annotate");
  const canControl = paired.capabilities.includes("control");
  const canVoice = paired.capabilities.includes("voice");
  const [api, setApi] = useState<ExcalidrawImperativeAPI | null>(null);
  const [status, setStatus] = useState("idle");
  const [lessons, setLessons] = useState<LessonEntry[]>([]);
  const [lesson, setLesson] = useState("");
  const [linkState, setLinkState] = useState<LinkState>("conectando");
  const [device, setDevice] = useState(paired.device_id);
  const [voiceHolder, setVoiceHolder] = useState<string | null | undefined>(undefined); // undefined: not heard yet
  // Why the board is frozen: the learner interrupted the tutor, or paused the lesson.
  const [frozen, setFrozen] = useState<FreezeReason | null>(null);
  const lastFreeze = useRef(0); // the seq of the last freeze taken
  const [running, setRunning] = useState<string | null>(null); // the lesson the session gives
  const [asking, setAsking] = useState(false); // whether to end the running session for another lesson
  const client = useRef<Voice | null>(null);
  const link = useRef<ReturnType<typeof liveLink> | null>(null);
  const deviceRef = useRef(device);
  deviceRef.current = device;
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
  // Live operations wait for their `present_at` on the shared clock; snapshots
  // cancel these pending timers and apply at once.
  const pendingPresent = useRef(new Set<() => void>());
  const lastPresentAt = useRef(0);

  const releaseVoice = useCallback(async () => {
    const voice = client.current;
    client.current = null;
    link.current?.send({ type: "release-voice" });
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
      if (typeof message === "object" && message !== null && (message as { type?: unknown }).type === "error") {
        const detail = (message as { error?: unknown }).error;
        setStatus(`error: ${typeof detail === "string" ? detail : "error del servidor"}`);
        return;
      }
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
          return;
        }
        const perform = () => {
          if (op.op === "unfreeze") {
            enqueue(() => {
              if (op.seq < lastFreeze.current) return;
              strokes.unfreeze();
              setFrozen(null);
            });
          } else {
            enqueue(() => draw(api, strokes, marks.current, op));
          }
        };
        const clock = link.current?.clock;
        if (!clock) {
          perform();
          return;
        }
        const now = clock.now();
        const requested = typeof op.present_at === "number" ? op.present_at : now;
        const at = Math.max(requested, lastPresentAt.current);
        lastPresentAt.current = at;
        if (at <= now) {
          perform();
          return;
        }
        const mine = generation.current;
        let fired = false;
        let cancel: (() => void) | null = null;
        const stop = () => {
          if (cancel) {
            cancel();
            cancel = null;
          }
          pendingPresent.current.delete(stop);
        };
        cancel = clock.scheduleAt(at, () => {
          fired = true;
          pendingPresent.current.delete(stop);
          cancel = null;
          if (mine !== generation.current) return;
          perform();
        });
        if (!fired) pendingPresent.current.add(stop);
      };
      if (isBoardSnapshot(message)) {
        // The server's board replaces ours, at once; what the learner has not sent yet stays.
        generation.current += 1;
        for (const stop of [...pendingPresent.current]) stop();
        pendingPresent.current.clear();
        lastPresentAt.current = 0;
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
      } else if (isCut(message)) {
        // The freeze inside a cut keeps its board sequence and applies at once.
        const freeze: BoardOp = {
          ...message.freeze,
          type: "board-op",
          session: message.freeze.session ?? message.session ?? undefined,
          reason: message.freeze.reason ?? message.reason,
        };
        for (const op of sequence.current.receive(freeze)) take(op);
      } else if (isVoiceLease(message)) {
        const holder = message.lease.holder;
        setVoiceHolder(holder);
        // The voice moved to another device: let go of the microphone and speaker.
        // Not on "nobody": that can be the end of the previous session, arriving on
        // the live link after this device has started the new one.
        if (holder && holder !== deviceRef.current && client.current) void releaseVoice();
      } else if (isAttached(message)) {
        deviceRef.current = message.device;
        setDevice(message.device);
      } else if (isSessionLesson(message)) {
        // Every device's picker shows the lesson being given.
        setRunning(message.lesson);
        if (message.lesson) setLesson(message.lesson);
      }
    },
    [api, enqueue, releaseVoice],
  );

  const receiveRef = useRef(receive);
  receiveRef.current = receive;
  const onUnauthorizedRef = useRef(onUnauthorized);
  onUnauthorizedRef.current = onUnauthorized;

  useEffect(() => {
    const live = liveLink({
      onMessage: (message) => receiveRef.current(message),
      onState: setLinkState,
      onUnauthorized: () => onUnauthorizedRef.current(),
    });
    link.current = live;
    return () => {
      const voice = client.current;
      client.current = null;
      if (voice) {
        live.send({ type: "release-voice" });
        voice.tracks().local.audio?.stop();
        void voice.disconnect();
      }
      live.close();
      if (link.current === live) link.current = null;
      generation.current += 1;
      for (const stop of [...pendingPresent.current]) stop();
      pendingPresent.current.clear();
    };
  }, []);

  useEffect(() => {
    if (!api || !svg.current) return;
    const strokes = new StrokeLayer(api, svg.current);
    layer.current = strokes;
    const follow = () => strokes.followView();
    // The learner's finished marks go to the server, which puts them on every board.
    const sendMarks = (_: unknown, state: Parameters<LearnerMarks["changes"]>[1]) => {
      if (!canAnnotate) return;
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
  }, [api, canAnnotate]);

  useEffect(() => {
    if (!api || !layer.current) return;
    for (const message of early.current.splice(0)) receive(message);
    const hooks: NonNullable<Window["__tizzai"]> = {
      receive,
      api,
      idle: () => queued.current === 0 && pendingPresent.current.size === 0,
      dropBoard: (ms) => link.current?.drop(ms),
      micLive: () => client.current?.tracks().local.audio?.readyState === "live",
      tutorAudio,
      voiceTransport: () => client.current?.transport ?? null,
      get device() {
        return deviceRef.current;
      },
      get clockOffset() {
        return link.current?.clock.offset ?? 0;
      },
      get clockSettled() {
        return link.current?.clock.settled ?? false;
      },
      serverTime: () => link.current?.serverTime() ?? performance.now() / 1000,
    };
    window.__tizzai = hooks;
    return () => {
      if (window.__tizzai === hooks) delete window.__tizzai;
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
    if (!canVoice) {
      setStatus("error: este dispositivo no puede llevar la voz");
      return;
    }
    // Starting from a click lets the browser play the tutor's voice.
    client.current = voiceClient({
      device: deviceRef.current,
      // Board operations arrive once over /api/live, with shared-clock present_at.
      // The RTVI copy on the voice channel stays ignored so it cannot beat it.
      onServerMessage: () => undefined,
      onStatus: setStatus,
    });
    setStatus("connecting");
    try {
      await client.current.connect();
    } catch (error) {
      setStatus(`error: ${String(error)}`);
    }
  };

  const start = async (confirm = false) => {
    if (!canControl) {
      setStatus("error: este dispositivo no puede controlar la lección");
      return;
    }
    const live = link.current;
    if (!live) {
      setStatus("error: no hay conexión con el servidor");
      return;
    }
    try {
      const answer = await live.startLesson(lesson, confirm);
      if (!answer.started) {
        if ("running" in answer) {
          setAsking(true);
        } else {
          setStatus(`error: ${answer.problems.join("; ")}`);
        }
        return;
      }
    } catch (error) {
      setStatus(`error: ${String(error)}`);
      return;
    }
    // The voice of an ended session, if this device had it, is let go before the new one.
    if (client.current) await releaseVoice();
    if (canVoice) await takeVoice();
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
    voiceHolder === undefined
      ? ""
      : voiceHolder === device
        ? "Tienes la voz"
        : voiceHolder
          ? "La voz está en otro dispositivo"
          : "Nadie tiene la voz";

  return (
    <div style={{ height: "100%", position: "relative" }}>
      <Excalidraw
        excalidrawAPI={setApi}
        initialData={{ appState: { viewBackgroundColor: "#ffffff", currentItemStrokeColor: LEARNER_COLOR } }}
        theme="light"
        viewModeEnabled={!canAnnotate}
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
        {canControl && (voiceHolder || frozen === "pause") && (
          <button onClick={pause} data-testid="pause">
            {frozen === "pause" ? "Seguir" : "Pausa"}
          </button>
        )}
        <label>
          Lección{" "}
          <select value={lesson} onChange={(e) => setLesson(e.target.value)} disabled={!canControl}>
            {lessons.map((l) => (
              <option key={`${l.private}-${l.id}`} value={l.id} disabled={l.problems.length > 0}>
                {lessonLabel(l)}
              </option>
            ))}
          </select>
        </label>
        {canVoice && voiceHolder === device && lesson === running ? (
          <button onClick={releaseVoice}>Terminar</button>
        ) : canVoice && voiceHolder && lesson === running ? (
          <button onClick={takeVoice} data-testid="take-voice">
            Usar este dispositivo para la voz
          </button>
        ) : canControl ? (
          <button onClick={() => start()} data-testid="start" disabled={!lesson}>
            Empezar la lección
          </button>
        ) : null}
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

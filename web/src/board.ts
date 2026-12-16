// The board protocol, as the devices receive it (server/tizzai/board.py is the source of truth).
// Every device gets a snapshot when it opens the board, then each board operation in
// sequence order; the voice device also gets the operations as RTVI server messages.

import { convertToExcalidrawElements, FONT_FAMILY } from "@excalidraw/excalidraw";
import type { ExcalidrawElement } from "@excalidraw/excalidraw/element/types";

export type ShapeKind = "rectangle" | "ellipse" | "diamond";

export interface Shape {
  id: string;
  kind: ShapeKind;
  label: string;
  x: number;
  y: number;
}

export interface AddShape {
  type: "board-op";
  seq: number;
  op: "add-shape";
  shape: Shape;
}

export type SignalMark = "circle" | "underline" | "pointer";

export interface Signal {
  type: "board-op";
  seq: number;
  op: "signal";
  shape_id: string;
  mark: SignalMark;
}

export interface ClearSignal {
  type: "board-op";
  seq: number;
  op: "clear-signal";
}

export interface CrossOut {
  type: "board-op";
  seq: number;
  op: "cross-out";
  shape_id: string;
}

export interface Arrow {
  id: string;
  from: string;
  to: string;
  label: string | null;
}

export interface Connect {
  type: "board-op";
  seq: number;
  op: "connect";
  arrow: Arrow;
}

export interface MoveView {
  type: "board-op";
  seq: number;
  op: "move-view";
  shape_id: string;
}

/** Move the view so that the whole board fits on screen (the recap). */
export interface FitBoard {
  type: "board-op";
  seq: number;
  op: "fit-board";
}

/** A learner's mark, put on the board or changed (same id); `element.customData.by` is "learner". */
export interface AnnotationAdded {
  type: "board-op";
  seq: number;
  op: "annotation-added";
  element: ExcalidrawElement;
}

export interface AnnotationRemoved {
  type: "board-op";
  seq: number;
  op: "annotation-removed";
  id: string;
}

export type FreezeReason = "interruption" | "pause";

/** The board stops animating: the learner interrupted the tutor, or paused the lesson. */
export interface Freeze {
  type: "board-op";
  seq: number;
  op: "freeze";
  reason: FreezeReason;
}

export interface Unfreeze {
  type: "board-op";
  seq: number;
  op: "unfreeze";
}

/** Every operation names the session it belongs to (tests may leave it out). Live operations carry `present_at` (server protocol seconds). */
export type BoardOp = (
  | AddShape
  | Signal
  | ClearSignal
  | CrossOut
  | Connect
  | MoveView
  | FitBoard
  | AnnotationAdded
  | AnnotationRemoved
  | Freeze
  | Unfreeze
) & { session?: string; present_at?: number };

/** The board so far: its operations in order. Applying them rebuilds the board. */
export interface BoardSnapshot {
  type: "board-snapshot";
  /** The session the board belongs to; null when no session runs. */
  session?: string | null;
  seq: number;
  ops: BoardOp[];
}

/** The voice lease: at most one device holds the voice, fenced by an epoch. */
export interface VoiceLease {
  holder: string | null;
  epoch: number;
  state: "idle" | "active";
}

export interface VoiceLeaseMessage {
  type: "voice-lease";
  lease: VoiceLease;
}

/** A cut: the board freezes at once; the embedded freeze keeps its board sequence. */
export interface Cut {
  type: "cut";
  session?: string | null;
  seq: number;
  reason: FreezeReason;
  at: number;
  freeze: Freeze & { session?: string | null };
}

/** The lesson the session gives; null when no session runs. */
export interface SessionLesson {
  type: "lesson";
  lesson: string | null;
}

export function isBoardOp(message: unknown): message is BoardOp {
  return typeof message === "object" && message !== null && (message as { type?: unknown }).type === "board-op";
}

export function isBoardSnapshot(message: unknown): message is BoardSnapshot {
  return typeof message === "object" && message !== null && (message as { type?: unknown }).type === "board-snapshot";
}

export function isVoiceLease(message: unknown): message is VoiceLeaseMessage {
  if (typeof message !== "object" || message === null) return false;
  const body = message as { type?: unknown; lease?: unknown };
  if (body.type !== "voice-lease" || typeof body.lease !== "object" || body.lease === null) return false;
  const lease = body.lease as { holder?: unknown };
  return lease.holder === null || typeof lease.holder === "string";
}

export function isCut(message: unknown): message is Cut {
  if (typeof message !== "object" || message === null) return false;
  const body = message as { type?: unknown; freeze?: unknown };
  if (body.type !== "cut" || typeof body.freeze !== "object" || body.freeze === null) return false;
  const freeze = body.freeze as { op?: unknown; seq?: unknown };
  return freeze.op === "freeze" && typeof freeze.seq === "number";
}

const SIZE: Record<ShapeKind, { width: number; height: number }> = {
  rectangle: { width: 220, height: 90 },
  ellipse: { width: 200, height: 110 },
  diamond: { width: 160, height: 160 },
};

/** The Excalidraw elements for a tutor shape: the shape and the label written on it. */
export function shapeElements(shape: Shape) {
  return convertToExcalidrawElements(
    [
      {
        type: shape.kind,
        id: shape.id,
        x: shape.x,
        y: shape.y,
        ...SIZE[shape.kind],
        ...INK,
        label: { text: shape.label, fontSize: 24, fontFamily: FONT_FAMILY.Excalifont },
        customData: TUTOR,
      },
    ],
    { regenerateIds: false },
  ).map((element) => ({ ...element, customData: { ...element.customData, by: "tutor" } }));
}

/** Every element of the board comes from a board operation, except what the learner has not sent yet. */
export function fromBoard(element: { customData?: Record<string, unknown> }): boolean {
  return element.customData?.by !== undefined;
}

/**
 * What a board operation draws: the elements it adds, the elements on the board it
 * changes, and the ids of the elements it takes off the board.
 */
export interface OpStrokes {
  elements: readonly ExcalidrawElement[];
  changed: readonly ExcalidrawElement[];
  removed?: readonly string[];
}

const NOTHING: OpStrokes = { elements: [], changed: [] };

/** Whether an element is one of the learner's marks, as the server sent it back. */
export function fromLearner(element: { customData?: Record<string, unknown> }): boolean {
  return element.customData?.by === "learner";
}

/**
 * What a board operation draws on the board, given the elements already on it
 * (by id). New operation kinds go here. Signals and view moves draw nothing on
 * the board: a signal lives on the stroke layer (see `lastSignal`).
 */
export function opElements(op: BoardOp, onBoard: (id: string) => ExcalidrawElement | undefined): OpStrokes {
  switch (op.op) {
    case "add-shape":
      return { elements: shapeElements(op.shape), changed: [] };
    case "connect": {
      const from = onBoard(op.arrow.from);
      const to = onBoard(op.arrow.to);
      if (!from || !to) return NOTHING;
      const { elements, shapes } = arrowElements(op.arrow, from, to);
      return { elements: byTutor(elements), changed: shapes };
    }
    case "cross-out": {
      const shape = onBoard(op.shape_id);
      if (!shape) return NOTHING;
      return { elements: byTutor(crossOutElements(op.shape_id, shape)), changed: [] };
    }
    case "annotation-added":
      return onBoard(op.element.id) ? { elements: [], changed: [op.element] } : { elements: [op.element], changed: [] };
    case "annotation-removed":
      return { elements: [], changed: [], removed: [op.id] };
    default:
      return NOTHING;
  }
}

/** The signal on the board after these operations: the last one, unless it was cleared. */
export function lastSignal(ops: readonly BoardOp[]): Signal | null {
  for (let i = ops.length - 1; i >= 0; i--) {
    const op = ops[i];
    if (op.op === "signal") return op;
    if (op.op === "clear-signal") return null;
  }
  return null;
}

/** Why the board is frozen after these operations, or null if it is not. */
export function frozenBy(ops: readonly BoardOp[]): FreezeReason | null {
  for (let i = ops.length - 1; i >= 0; i--) {
    const op = ops[i];
    if (op.op === "freeze") return op.reason;
    if (op.op === "unfreeze") return null;
  }
  return null;
}

// Labels that convert generates for a tutor element may not carry its customData.
function byTutor(elements: readonly ExcalidrawElement[]): ExcalidrawElement[] {
  return elements.map((e) => ({ ...e, customData: { ...e.customData, ...TUTOR } }));
}

/**
 * Applies board operations in sequence order, each once, whatever channel brings them.
 * An operation that arrives early waits for the ones before it.
 *
 * Each session numbers its operations from 1, so an operation of another session
 * than the board's (one still on its way after a lesson switch) is dropped.
 */
export class BoardSequence {
  seq = 0;
  private session: string | null | undefined = undefined; // undefined: no snapshot yet
  private early = new Map<number, BoardOp>();

  /** Resets to a snapshot; returns the operations to apply from the empty board. */
  reset(snapshot: BoardSnapshot): BoardOp[] {
    this.seq = 0;
    this.session = snapshot.session;
    for (const [s, op] of [...this.early]) if (s <= snapshot.seq || !this.ours(op)) this.early.delete(s);
    const ready: BoardOp[] = [];
    for (const op of snapshot.ops) {
      if (op.seq !== this.seq + 1) continue;
      this.seq = op.seq;
      ready.push(op);
    }
    return [...ready, ...this.drain()];
  }

  /** Takes one operation in; returns the operations now ready to apply, in order. */
  receive(op: BoardOp): BoardOp[] {
    if (op.seq <= this.seq) return []; // already applied
    // Before the session's snapshot, an operation waits: the snapshot says whose it is.
    if (this.session && !this.ours(op)) return [];
    this.early.set(op.seq, op);
    return this.drain();
  }

  private ours(op: BoardOp): boolean {
    return op.session === undefined || op.session === this.session;
  }

  private drain(): BoardOp[] {
    const ready: BoardOp[] = [];
    for (let next = this.early.get(this.seq + 1); next; next = this.early.get(this.seq + 1)) {
      this.early.delete(next.seq);
      this.seq = next.seq;
      ready.push(next);
    }
    return ready;
  }
}

// The board's look: dark ink on white, hand-drawn, an orange signal and a red cross.
const INK = { strokeColor: "#1e1e1e", strokeWidth: 2, roughness: 1 } as const;
const SIGNAL_COLOR = "#f08c00";
const CROSS_COLOR = "#e03131";
const TUTOR = { by: "tutor" };

type Box = Pick<ExcalidrawElement, "type" | "x" | "y" | "width" | "height">;

/** Two red strokes across a shape whose idea is rejected. */
export function crossOutElements(shapeId: string, shape: Box) {
  // Cross the shape itself, not its bounding box: inside an ellipse or a diamond
  // the box's corners are empty.
  const { x, y, width: w, height: h } = shape;
  const share = shape.type === "ellipse" ? (1 - Math.SQRT1_2) / 2 : shape.type === "diamond" ? 0.25 : 0;
  const ix = Math.max(6, share * w);
  const iy = Math.max(6, share * h);
  const stroke = (n: number, from: [number, number], to: [number, number]) => ({
    type: "line" as const,
    id: `cross:${shapeId}:${n}`,
    x: from[0],
    y: from[1],
    width: Math.abs(to[0] - from[0]),
    height: Math.abs(to[1] - from[1]),
    points: [
      [0, 0],
      [to[0] - from[0], to[1] - from[1]],
    ] as [number, number][],
    strokeColor: CROSS_COLOR,
    strokeWidth: 3,
    roughness: 1,
    customData: TUTOR,
  });
  return convertToExcalidrawElements(
    [
      stroke(1, [x + ix, y + iy], [x + w - ix, y + h - iy]),
      stroke(2, [x + w - ix, y + iy], [x + ix, y + h - iy]),
    ],
    { regenerateIds: false },
  );
}

/**
 * An arrow from one shape on the board to another, bound to both so it follows
 * them if they move, with its label written on it. Returns the arrow's elements
 * and the two shapes, updated to know the arrow is bound to them.
 */
export function arrowElements(arrow: Arrow, from: ExcalidrawElement, to: ExcalidrawElement) {
  const start = edgePoint(from, center(to));
  const end = edgePoint(to, center(from));
  const converted = convertToExcalidrawElements(
    [
      boxSkeleton(from),
      boxSkeleton(to),
      {
        type: "arrow",
        id: arrow.id,
        x: start[0],
        y: start[1],
        points: [
          [0, 0],
          [end[0] - start[0], end[1] - start[1]],
        ],
        start: { id: from.id },
        end: { id: to.id },
        ...INK,
        ...(arrow.label
          ? { label: { text: arrow.label, fontSize: 20, fontFamily: FONT_FAMILY.Excalifont } }
          : {}),
        customData: TUTOR,
      },
    ],
    { regenerateIds: false },
  );
  const elements = converted.filter(
    (e) => e.id === arrow.id || ("containerId" in e && e.containerId === arrow.id),
  );
  const bound = { id: arrow.id, type: "arrow" as const };
  const shapes = [from, to].map((shape) => ({
    ...shape,
    boundElements: [...(shape.boundElements ?? []), bound],
    version: shape.version + 1,
    versionNonce: Math.floor(Math.random() * 2 ** 31),
    updated: Date.now(),
  }));
  return { elements, shapes };
}

/** The marks of a signal on a shape: a circle around it, an underline or a pointer. */
export function signalElements(shapeId: string, mark: SignalMark, shape: Box) {
  const { x, y, width: w, height: h } = shape;
  const common = { id: `signal:${shapeId}`, strokeColor: SIGNAL_COLOR, roughness: 1 };
  if (mark === "underline") {
    return convertToExcalidrawElements(
      [
        {
          type: "line",
          ...common,
          x: x + 4,
          y: y + h + 12,
          width: w - 8,
          height: 0,
          points: [
            [0, 0],
            [w - 8, 0],
          ],
          strokeWidth: 3,
        },
      ],
      { regenerateIds: false },
    );
  }
  if (mark === "pointer") {
    // From up and to the left, its tip just off the shape's outline.
    const from: [number, number] = [x - 100, y - 70];
    const tip = edgePoint(shape, from, 6);
    return convertToExcalidrawElements(
      [
        {
          type: "arrow",
          ...common,
          x: from[0],
          y: from[1],
          points: [
            [0, 0],
            [tip[0] - from[0], tip[1] - from[1]],
          ],
          strokeWidth: 3,
        },
      ],
      { regenerateIds: false },
    );
  }
  const margin = 14;
  return convertToExcalidrawElements(
    [
      {
        type: "ellipse",
        ...common,
        x: x - margin,
        y: y - margin,
        width: w + 2 * margin,
        height: h + 2 * margin,
        strokeWidth: 2.5,
        backgroundColor: "transparent",
      },
    ],
    { regenerateIds: false },
  );
}

function boxSkeleton(e: ExcalidrawElement) {
  const type = e.type === "ellipse" || e.type === "diamond" ? e.type : "rectangle";
  return { type, id: e.id, x: e.x, y: e.y, width: e.width, height: e.height } as const;
}

function center(e: Box): [number, number] {
  return [e.x + e.width / 2, e.y + e.height / 2];
}

/** Where the line from a shape's centre towards a point leaves the shape, plus a small gap. */
function edgePoint(e: Box, toward: [number, number], gap = 8): [number, number] {
  const [cx, cy] = center(e);
  const dx = toward[0] - cx;
  const dy = toward[1] - cy;
  const length = Math.hypot(dx, dy) || 1;
  const [ux, uy] = [dx / length, dy / length];
  const [hw, hh] = [e.width / 2, e.height / 2];
  let r: number;
  if (e.type === "ellipse") r = 1 / Math.hypot(ux / hw, uy / hh);
  else if (e.type === "diamond") r = 1 / (Math.abs(ux) / hw + Math.abs(uy) / hh);
  else r = Math.min(hw / Math.abs(ux || 1e-9), hh / Math.abs(uy || 1e-9));
  return [cx + ux * (r + gap), cy + uy * (r + gap)];
}

export function isSessionLesson(message: unknown): message is SessionLesson {
  return typeof message === "object" && message !== null && (message as { type?: unknown }).type === "lesson";
}

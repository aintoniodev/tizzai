// The board protocol, as the devices receive it (server/tizzai/board.py is the source of truth).
// Every device gets a snapshot when it opens the board, then each board operation in
// sequence order; the voice device also gets the operations as RTVI server messages.

import { convertToExcalidrawElements, FONT_FAMILY } from "@excalidraw/excalidraw";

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

export type BoardOp = AddShape;

/** The board so far: its operations in order. Applying them rebuilds the board. */
export interface BoardSnapshot {
  type: "board-snapshot";
  seq: number;
  ops: BoardOp[];
}

/** Which device carries the microphone and speaker; null when none does. */
export interface VoiceDevice {
  type: "voice-device";
  device: string | null;
}

export function isBoardOp(message: unknown): message is BoardOp {
  return typeof message === "object" && message !== null && (message as { type?: unknown }).type === "board-op";
}

export function isBoardSnapshot(message: unknown): message is BoardSnapshot {
  return typeof message === "object" && message !== null && (message as { type?: unknown }).type === "board-snapshot";
}

export function isVoiceDevice(message: unknown): message is VoiceDevice {
  return typeof message === "object" && message !== null && (message as { type?: unknown }).type === "voice-device";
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
        strokeColor: "#1e1e1e",
        label: { text: shape.label, fontSize: 24, fontFamily: FONT_FAMILY.Excalifont },
      },
    ],
    { regenerateIds: false },
  ).map((element) => ({ ...element, customData: { ...element.customData, by: "tutor" } }));
}

type Elements = ReturnType<typeof shapeElements>;

/** Every element of the board comes from a board operation, except what the learner has not sent yet. */
export function fromBoard(element: { customData?: Record<string, unknown> }): boolean {
  return element.customData?.by !== undefined;
}

/** The elements a board operation adds to the board. New operation kinds go here. */
export function opElements(op: BoardOp): Elements {
  switch (op.op) {
    case "add-shape":
      return shapeElements(op.shape);
    default:
      return [];
  }
}

/**
 * Applies board operations in sequence order, each once, whatever channel brings them.
 * An operation that arrives early waits for the ones before it.
 */
export class BoardSequence {
  seq = 0;
  private early = new Map<number, BoardOp>();

  /** Resets to a snapshot; returns the operations to apply from the empty board. */
  reset(snapshot: BoardSnapshot): BoardOp[] {
    this.seq = 0;
    for (const s of [...this.early.keys()]) if (s <= snapshot.seq) this.early.delete(s);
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
    this.early.set(op.seq, op);
    return this.drain();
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

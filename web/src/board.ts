// The board protocol, as the devices receive it (server/tizzai/board.py is the source of truth).
// Board operations arrive as RTVI server messages, in sequence order.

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

export type BoardOp = AddShape | Signal | ClearSignal | CrossOut | Connect | MoveView;

export function isBoardOp(message: unknown): message is BoardOp {
  return (
    typeof message === "object" &&
    message !== null &&
    (message as { type?: unknown }).type === "board-op"
  );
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
  );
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

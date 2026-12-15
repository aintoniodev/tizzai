// The board protocol, as the devices receive it (server/tizzai/board.py is the source of truth).
// Board operations arrive as RTVI server messages, in sequence order.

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

/** Move the view so that the whole board fits on screen (the recap). */
export interface FitBoard {
  type: "board-op";
  seq: number;
  op: "fit-board";
}

export type BoardOp = AddShape | FitBoard;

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
        strokeColor: "#1e1e1e",
        label: { text: shape.label, fontSize: 24, fontFamily: FONT_FAMILY.Excalifont },
        customData: { by: "tutor" },
      },
    ],
    { regenerateIds: false },
  );
}

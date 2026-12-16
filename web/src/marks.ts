// The learner's marks (annotations): what a device sends to the server, and when.
// The learner draws with Excalidraw's own tools, the pencil included. A finished
// mark goes to the server, which sends it back to every device as a board operation
// (`annotation-added`), marked `customData.by = "learner"`; the device that drew it
// then replaces its own copy with the server's, same id.

import type { ExcalidrawElement } from "@excalidraw/excalidraw/element/types";
import type { AppState } from "@excalidraw/excalidraw/types";

/** The learner's ink: blue, apart from the tutor's dark ink (server/tizzai/board.py). */
export const LEARNER_COLOR = "#1971c2";

/** The kinds of mark the server takes (server/tizzai/annotation.py, KINDS). */
const MARK_KINDS = new Set(["freedraw", "line", "arrow", "rectangle", "ellipse", "diamond", "text"]);

export type MarkMessage = { type: "annotate"; element: ExcalidrawElement } | { type: "erase"; id: string };

type Busy = Pick<
  AppState,
  "newElement" | "multiElement" | "editingTextElement" | "selectedElementsAreBeingDragged" | "isResizing" | "isRotating"
>;

/** Whether the learner is still drawing, typing, dragging or resizing: a mark is not finished. */
function busy(state: Busy): boolean {
  return Boolean(
    state.newElement ||
      state.multiElement ||
      state.editingTextElement ||
      state.selectedElementsAreBeingDragged ||
      state.isResizing ||
      state.isRotating,
  );
}

/**
 * Tracks which version of each learner mark the server has, and works out what
 * to send when the board changes: a mark new or changed since, or one erased.
 */
export class LearnerMarks {
  // The version of each mark the server has, or "erased".
  private known = new Map<string, number | "erased">();

  /** The messages to send for the board as it is now. */
  changes(elements: readonly ExcalidrawElement[], state: Busy): MarkMessage[] {
    if (busy(state)) return [];
    const tutor = new Set(elements.filter((e) => e.customData?.by === "tutor").map((e) => e.id));
    const messages: MarkMessage[] = [];
    for (const e of elements) {
      if (e.customData?.by === "tutor" || !MARK_KINDS.has(e.type)) continue;
      // A label of a tutor shape or arrow is the tutor's.
      if ("containerId" in e && e.containerId && tutor.has(e.containerId)) continue;
      const known = this.known.get(e.id);
      if (e.isDeleted) {
        if (known !== undefined && known !== "erased") {
          messages.push({ type: "erase", id: e.id });
          this.known.set(e.id, "erased");
        }
      } else if (known !== e.version && !(e.type === "text" && !("text" in e && e.text.trim()))) {
        messages.push({ type: "annotate", element: e });
        this.known.set(e.id, e.version);
      }
    }
    return messages;
  }

  /** The server has this version of a mark (it came on the board). */
  onBoard(element: ExcalidrawElement) {
    this.known.set(element.id, element.version);
  }

  /** The mark left the board. */
  erased(id: string) {
    this.known.set(id, "erased");
  }

  /** A snapshot came: the server has exactly its marks; any other mark is sent again. */
  reset(marks: readonly ExcalidrawElement[]) {
    this.known.clear();
    for (const mark of marks) this.onBoard(mark);
  }
}

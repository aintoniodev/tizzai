// The stroke layer (ADR-0002): an SVG laid over the board, in scene coordinates.
//
// A tutor stroke is exported to SVG with Excalidraw's own renderer (same seed, so
// it looks exactly like the element it becomes), drawn on the layer path by path
// with the dash-offset draw-on pattern, and then committed to the scene as
// ordinary Excalidraw elements. Signals live only on the layer: they point at
// what the tutor talks about and go away once the talk moves on.

import { CaptureUpdateAction, exportToSvg, getCommonBounds } from "@excalidraw/excalidraw";
import type { ExcalidrawElement } from "@excalidraw/excalidraw/element/types";
import type { ExcalidrawImperativeAPI } from "@excalidraw/excalidraw/types";

const SVG_NS = "http://www.w3.org/2000/svg";

/** How long one tutor stroke takes to draw, in ms (the spec says about half a second). */
export const STROKE_MS = 500;
const SIGNAL_MS = 350;

export class StrokeLayer {
  private readonly running = new Set<Animation>();
  private signalGroup: SVGGElement | null = null;
  /** While frozen nothing is animated: strokes and signals appear whole, at once. */
  frozen = false;

  constructor(
    private readonly api: ExcalidrawImperativeAPI,
    private readonly svg: SVGSVGElement,
  ) {
    this.followView();
  }

  /** Keep the layer's scene coordinates on top of the board's current scroll and zoom. */
  followView() {
    const { scrollX, scrollY, zoom, width, height } = this.api.getAppState();
    const box = `${-scrollX} ${-scrollY} ${width / zoom.value} ${height / zoom.value}`;
    if (this.svg.getAttribute("viewBox") !== box) this.svg.setAttribute("viewBox", box);
  }

  /**
   * Draw elements stroke by stroke, then commit them to the board, together with
   * any elements already on the board that they change (``changed``, by id).
   */
  async draw(id: string, elements: readonly ExcalidrawElement[], changed: readonly ExcalidrawElement[] = []) {
    const group = await this.render(elements);
    group.dataset.strokeId = id;
    await this.animate(group, STROKE_MS);
    const replace = new Map(changed.map((e) => [e.id, e]));
    const scene = this.api.getSceneElementsIncludingDeleted().map((e) => replace.get(e.id) ?? e);
    this.api.updateScene({
      elements: [...scene, ...elements],
      // Tutor strokes are not the learner's to undo.
      captureUpdate: CaptureUpdateAction.NEVER,
    });
    // Let the canvas paint the committed elements before the layer lets go of them.
    await nextFrame();
    await nextFrame();
    group.remove();
  }

  /**
   * Show a signal made of these elements; it replaces any signal shown before.
   * Without `animate` it appears whole at once, as when a snapshot is replayed.
   */
  async signal(shapeId: string, mark: string, elements: readonly ExcalidrawElement[], animate = true) {
    this.clearSignal();
    const group = await this.render(elements);
    group.dataset.signal = shapeId;
    group.dataset.mark = mark;
    this.signalGroup = group;
    if (animate) await this.animate(group, SIGNAL_MS);
  }

  clearSignal() {
    this.signalGroup?.remove();
    this.signalGroup = null;
  }

  /** Bring every stroke being drawn to its end at once. */
  finish() {
    for (const animation of [...this.running]) animation.finish();
  }

  /** Stop animating: what is being drawn ends at once, and so does whatever comes next. */
  freeze() {
    this.frozen = true;
    this.finish();
  }

  unfreeze() {
    this.frozen = false;
  }

  private async render(elements: readonly ExcalidrawElement[]): Promise<SVGGElement> {
    const exported = await exportToSvg({
      elements,
      appState: { exportBackground: false, viewBackgroundColor: "#ffffff" },
      files: null,
      exportPadding: 0,
      skipInliningFonts: true,
    });
    // With no padding the export starts at the elements' top-left corner.
    const [minX, minY] = getCommonBounds(elements);
    const group = document.createElementNS(SVG_NS, "g");
    group.setAttribute("transform", `translate(${minX} ${minY})`);
    for (const node of [...exported.childNodes]) {
      if (node instanceof Element && node.tagName.toLowerCase() === "defs") continue;
      group.appendChild(node);
    }
    this.svg.appendChild(group);
    return group;
  }

  /** Draw the group's strokes one after another, then fade in its fills and text. */
  private async animate(group: SVGGElement, ms: number) {
    const paths = [...group.querySelectorAll<SVGGeometryElement>("path, line, polyline, polygon")];
    const strokes = paths.filter(
      (p) => p.getAttribute("fill") === "none" && p.getAttribute("stroke") !== "none",
    );
    const fades = [
      ...paths.filter((p) => !strokes.includes(p)),
      ...group.querySelectorAll<SVGElement>("text"),
    ];
    const each = ms / Math.max(strokes.length, 1);
    const animations = strokes.map((path, i) => {
      path.setAttribute("pathLength", "1");
      path.style.strokeDasharray = "1";
      path.style.strokeDashoffset = "1";
      return path.animate([{ strokeDashoffset: 1 }, { strokeDashoffset: 0 }], {
        duration: each,
        delay: i * each,
        easing: "ease-in-out",
        fill: "forwards",
      });
    });
    for (const node of fades) {
      animations.push(
        node.animate([{ opacity: 0 }, { opacity: 1 }], {
          duration: ms * 0.4,
          delay: ms * 0.6,
          easing: "ease-out",
          fill: "forwards",
        }),
      );
    }
    for (const a of animations) this.running.add(a);
    if (this.frozen) this.finish();
    try {
      await Promise.all(animations.map((a) => a.finished));
    } finally {
      for (const a of animations) this.running.delete(a);
    }
  }
}

function nextFrame() {
  return new Promise<void>((done) => requestAnimationFrame(() => done()));
}

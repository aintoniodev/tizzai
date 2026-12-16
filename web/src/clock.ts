// The shared session clock: protocol times are server monotonic seconds. Devices
// measure the offset to that clock with clock-ping/clock-pong and schedule
// presentation against `now()`.

export interface ClockPong {
  id?: unknown;
  t0: number;
  t1: number;
  t2: number;
}

export class ClockSync {
  offset = 0;
  samples = 0;

  /** The client's monotonic seconds, in the same base as clock-ping `t0`/`t3`. */
  clientNow(): number {
    return performance.now() / 1000;
  }

  /** Forwards a clock-pong: t0/t3 are client times, t1/t2 server protocol times. */
  onPong(pong: Pick<ClockPong, "t0" | "t1" | "t2">): void {
    const { t0, t1, t2 } = pong;
    if (!Number.isFinite(t0) || !Number.isFinite(t1) || !Number.isFinite(t2)) return;
    const t3 = this.clientNow();
    this.offset = (t1 - t0 + (t2 - t3)) / 2;
    this.samples += 1;
  }

  /** The server's protocol clock now, in seconds. */
  now(): number {
    return this.clientNow() + this.offset;
  }

  get settled(): boolean {
    return this.samples > 0;
  }

  /**
   * Calls `fn` when the server clock reaches `serverTime`. If that instant has
   * passed, `fn` runs immediately. Returns a function that cancels a pending call.
   */
  scheduleAt(serverTime: number, fn: () => void): () => void {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const arm = () => {
      if (cancelled) return;
      const remaining = (serverTime - this.now()) * 1000;
      if (remaining <= 0) {
        cancelled = true;
        timer = undefined;
        fn();
        return;
      }
      timer = setTimeout(arm, remaining);
    };

    arm();
    return () => {
      cancelled = true;
      if (timer !== undefined) {
        clearTimeout(timer);
        timer = undefined;
      }
    };
  }
}

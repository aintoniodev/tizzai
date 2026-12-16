// The lessons the session server can give (server/tizzai/bot.py, GET /api/lessons),
// and the choice of one (server/tizzai/host.py, POST /api/session).
// A lesson with problems is listed so its author sees why, but it cannot be started.

export interface LessonEntry {
  id: string;
  title: string;
  private: boolean;
  problems: string[];
}

export async function fetchLessons(): Promise<LessonEntry[]> {
  const response = await fetch("/api/lessons");
  if (!response.ok) throw new Error(`GET /api/lessons: ${response.status}`);
  return (await response.json()) as LessonEntry[];
}

/** What the session server answers when a device chooses a lesson. */
export type LessonStart =
  | { started: true }
  | { started: false; problems: string[] }
  /** Another lesson's session is running: the learner must confirm ending it first. */
  | { started: false; running: string };

/**
 * Asks the session server to give a lesson (POST /api/session). Another lesson
 * replaces a running session only with `confirm`, once the learner said so.
 */
export async function startLesson(lesson: string, confirm = false): Promise<LessonStart> {
  const response = await fetch("/api/session", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ lesson, confirm }),
  });
  if (response.status === 409) return { started: false, ...((await response.json()) as { running: string }) };
  if (response.status === 422) return { started: false, ...((await response.json()) as { problems: string[] }) };
  if (!response.ok) throw new Error(`POST /api/session: ${response.status}`);
  return { started: true };
}

export function lessonLabel(lesson: LessonEntry): string {
  if (lesson.problems.length) return `${lesson.title} (no se puede dar: ${lesson.problems.join("; ")})`;
  return lesson.private ? `${lesson.title} (privada)` : lesson.title;
}

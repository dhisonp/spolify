export type Kind = "track" | "artist" | "album";
export type Seed = { kind: Kind; id: string; name: string; detail: string };
export type Track = {
  id: string;
  name: string;
  artist: string;
  duration_ms: number;
  year: number | null;
  explicit: boolean;
};
export type Preview = { draft_id: string | null; tracks: Track[] };
export type Profile = { id: string; display_name: string | null };

export class ApiError extends Error {
  constructor(public readonly code: string, message: string) {
    super(message);
  }
}

export async function api<T>(path: string): Promise<T> {
  return request<T>(path);
}

export async function post<T>(path: string, body?: object): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, options);
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new ApiError(error.code ?? "request_failed", error.message ?? "Reclify could not complete the request.");
  }
  if (response.status === 204) return undefined as T;
  return response.json();
}

export function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : "Something went wrong. Try again.";
}

export function seedFromLink(value: string): { kind: Kind; id: string } | undefined {
  let match = /^spotify:(track|artist|album):([A-Za-z0-9]{22})$/.exec(value);
  if (!match) {
    try {
      const url = new URL(value);
      if (url.origin !== "https://open.spotify.com") return;
      match = /^\/(?:intl-[a-z-]+\/)?(track|artist|album)\/([A-Za-z0-9]{22})\/?$/.exec(url.pathname);
    } catch {
      return;
    }
  }
  if (!match) return;
  const [, kind, id] = match;
  if (kind === "track" || kind === "artist" || kind === "album") return { kind, id };
}

export function trackDuration(ms: number) {
  const seconds = Math.floor(ms / 1000);
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

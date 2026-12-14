export async function catalogApi<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(`/api/admin/catalog${path}`, {
    credentials: "same-origin",
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    if (response.status === 401) throw new Error("Сессия истекла. Откройте CRATE снова.");
    if (response.status === 403) throw new Error("Нужен доступ администратора.");
    throw new Error(typeof data?.detail === "string" ? data.detail : `Запрос не выполнен (${response.status}).`);
  }
  return response.json();
}

export type Page<T> = { items: T[]; next: number | null };
export type Version = number | null;
export type Decision = "approved" | "rejected" | "disputed" | "undo";
export type Progress = "in_review" | "needs_correction" | "verified" | "undo";
export type DateParts = { year: number | null; month: number | null; day: number | null };
export type Artist = {
  id: number; name: string; country_code: string | null; mbid: string; aliases: string[];
  import_status: string; review_status: string; total: number; available: number; approved: number;
  disputed: number; decided: number; version: Version; reviewed_at: string | null;
};
export type Group = { mbid: string; title: string; credit: string | null; category: string; editions: number };
export type Edition = {
  mbid: string; group_mbid: string; title: string; credit: string | null; dates: DateParts[];
  status: string | null; published: boolean; complete: boolean; category: string; group_title: string;
  edition_count: number; review_status: string | null; version: Version;
};
export type Track = {
  mbid: string; candidate_mbid: string | null; recording_mbid: string | null; disc: number; number: string; title: string; credit: string | null;
  duration_ms: number | null; automatic: string | null; reasons: string[]; placement: string | null;
  admission: string | null; in_artist: boolean; published: boolean; version: Version;
};
export type Recording = {
  mbid: string; title: string; credit: string | null; duration_ms: number | null; isrcs: string[];
  automatic: string; reasons: string[]; admission: string | null; version: Version;
  existence: string | null; existence_version: Version; duplicate_flag: string | null; flag_version: Version;
  canonical: string | null; published_admission: boolean | null;
};
export type Pair = {
  id: number; left_mbid: string; right_mbid: string | null; right_key: string; isrcs: string[];
  left_title?: string; right_title?: string; decision: string | null; version: Version; canonical?: string;
};
export type Change = {
  id: number; scope: string; actor: number; target: string; context: string; at: string; comment: string;
  previous: Record<string, unknown> | null; value: Record<string, unknown> | null; artist?: string;
};
export type Checkpoint = { artist_id: number; group?: string; edition?: string };

import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import client from "./client";

export interface UserDocSection {
  anchor: string;
  heading: string;
  level: number;
}

export interface UserDocSummary {
  slug: string;
  title: string;
  sections: UserDocSection[];
}

export interface UserDocDetail extends UserDocSummary {
  markdown: string;
}

export interface DocViewerTarget {
  slug: string;
  anchor?: string;
}

export interface UserDocSearchHit {
  slug: string;
  title: string;
  anchor: string | null;
  heading: string;
  excerpt: string;
  score: number;
}

export interface UserDocSearchResult {
  query: string;
  hits: UserDocSearchHit[];
}

/** Parse a relative `.md` (optionally prefixed with `./` or `docs/`) or `#anchor` link into
 *  a guide target; returns null for external URLs, unsupported schemes, or paths outside the
 *  allowlisted top-level `docs/*.md` index. */
export function parseDocHref(
  href: string,
  docsIndex: Map<string, UserDocSummary>,
  currentSlug?: string,
): DocViewerTarget | null {
  if (href.startsWith("#")) {
    if (!currentSlug) return null;
    const anchor = href.slice(1).trim().toLowerCase();
    return anchor ? { slug: currentSlug, anchor } : null;
  }
  if (/^[a-z][a-z0-9+.-]*:/i.test(href) || href.startsWith("//")) return null;
  const hash = href.indexOf("#");
  const rawPath = hash >= 0 ? href.slice(0, hash) : href;
  const rawAnchor = hash >= 0 ? href.slice(hash + 1) : undefined;
  const cleaned = rawPath.replace(/^\.\//, "").replace(/^docs\//i, "");
  if (cleaned.includes("/") || cleaned.includes("..") || !cleaned.toLowerCase().endsWith(".md")) {
    return null;
  }
  const slug = cleaned.slice(0, -3).toLowerCase();
  const known = docsIndex.size > 0 ? docsIndex.has(slug) : /^[a-z0-9-]+$/.test(slug);
  if (!known) return null;
  return { slug, anchor: rawAnchor?.trim().toLowerCase() || undefined };
}

export const USER_DOCS_KEY = ["user-docs"] as const;
export const userDocKey = (slug: string) => ["user-doc", slug] as const;
export const userDocsSearchKey = (q: string) => ["user-docs-search", q] as const;

export const docsApi = {
  list: () => client.get<{ docs: UserDocSummary[] }>("/docs").then((r) => r.data.docs),
  get: (slug: string) => client.get<UserDocDetail>(`/docs/${encodeURIComponent(slug)}`).then((r) => r.data),
  search: (q: string, limit = 15) =>
    client
      .get<UserDocSearchResult>("/docs/search", { params: { q: q.slice(0, 200), limit } })
      .then((r) => r.data),
};

/** Full query state + O(1) slug map for the allowlisted top-level Crucible user docs. */
export function useUserDocsList() {
  const query = useQuery({
    queryKey: USER_DOCS_KEY,
    queryFn: docsApi.list,
    staleTime: Infinity,
  });
  const docsIndex = useMemo(() => new Map((query.data ?? []).map((d) => [d.slug, d])), [query.data]);
  return { ...query, docsIndex };
}

/** All indexed top-level Crucible user docs keyed by slug, for O(1) chip validation. */
export function useUserDocsIndex(): Map<string, UserDocSummary> {
  return useUserDocsList().docsIndex;
}

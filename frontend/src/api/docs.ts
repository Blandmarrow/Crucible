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

export const USER_DOCS_KEY = ["user-docs"] as const;
export const userDocKey = (slug: string) => ["user-doc", slug] as const;

export const docsApi = {
  list: () => client.get<{ docs: UserDocSummary[] }>("/docs").then((r) => r.data.docs),
  get: (slug: string) => client.get<UserDocDetail>(`/docs/${encodeURIComponent(slug)}`).then((r) => r.data),
};

/** All indexed top-level Crucible user docs keyed by slug, for O(1) chip validation. */
export function useUserDocsIndex(): Map<string, UserDocSummary> {
  const { data } = useQuery({
    queryKey: USER_DOCS_KEY,
    queryFn: docsApi.list,
    staleTime: Infinity,
  });
  return useMemo(() => new Map((data ?? []).map((d) => [d.slug, d])), [data]);
}

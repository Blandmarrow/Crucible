export interface BooruTag {
  tag: string;
  count: number;
  category: string;
  source: string;
}

/** One caption part's Danbooru check (`POST /booru/check`, #50). */
export type TagCheckStatus = "ok" | "alias" | "rare" | "missing";

export interface TagCheckResult {
  /** The caption part as written, which Replace looks for. */
  input: string;
  /** The part as a Danbooru tag name. */
  name: string;
  status: TagCheckStatus;
  count: number;
  category: string | null;
  /** The alias target, or the close tag with the most posts. */
  suggestion: { name: string; count: number } | null;
}

export interface TagCheckResponse {
  results: TagCheckResult[];
  /** False when some suggestions could not be fetched or were not tried. */
  suggestions_complete: boolean;
}

/** The offline synonym dictionary's install state (`GET /dictionary/status`, #52). */
export type DictionaryState = "missing" | "downloading" | "converting" | "ready" | "failed";

export interface DictionaryStatus {
  installed: boolean;
  state: DictionaryState;
  /** 0–100 while downloading; -1 when unknown (converting, or no Content-Length). */
  percent: number;
  message: string;
  error: string | null;
  size_bytes: number | null;
  edition: string;
}

/** `GET /dictionary/synonyms`: the meanings of a word or its base forms. */
export interface SynonymSense {
  /** The base form this meaning belongs to (`goose` for `geese`). */
  lemma: string;
  pos: "n" | "v" | "a" | "r";
  definition: string;
  words: string[];
}

export interface SynonymsResponse {
  /** The lookup key: lowercase, `_` as a space. */
  word: string;
  lemmas: string[];
  senses: SynonymSense[];
}

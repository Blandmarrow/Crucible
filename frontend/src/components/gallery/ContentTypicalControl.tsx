import { useQuery } from "@tanstack/react-query";
import { contentGroupKeys, contentGroupsApi, type ContentTypical } from "../../api/contentGroups";
import { isNotFound } from "../../utils/apiError";
import type { FilterLink } from "../../utils/filterLink";

/**
 * Beside the gallery's link chip while it holds a content group (M12 batch H): the
 * Typical select, which narrows the group to its quarter nearest the centre or farthest
 * from it by rewriting the chip's spec (ruling 9, in place of a "typical first" sort), or,
 * once a regroup has replaced the group, a line saying so in place of an unexplained empty
 * grid. See docs/dev/analyst/content-groups.md.
 */
export default function ContentTypicalControl({ link, onChange }: {
  link: FilterLink;
  onChange: (link: FilterLink) => void;
}) {
  const groupId = link.spec.content_group!;
  const { error } = useQuery({
    queryKey: contentGroupKeys.group(groupId),
    queryFn: () => contentGroupsApi.group(groupId),
    retry: (count, err) => !isNotFound(err) && count < 2,
  });
  if (isNotFound(error)) {
    return (
      <span role="status" data-testid="content-replaced" style={{ fontSize: 12, color: "var(--warn)" }}>
        A regroup replaced this group: open it again from the Health page.
      </span>
    );
  }
  const value = link.spec.content_typical ?? "all";
  return (
    <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--fg-mute)" }}>
      Typical
      <select
        className="input"
        style={{ fontSize: 12, padding: "3px 6px" }}
        aria-label="Typical"
        data-testid="content-typical"
        value={value}
        onChange={(e) => {
          const v = e.target.value;
          const spec = { ...link.spec };
          if (v === "all") delete spec.content_typical;
          else spec.content_typical = v as ContentTypical;
          onChange({ ...link, spec });
        }}
      >
        <option value="all">All of the group</option>
        <option value="most">Most typical 25%</option>
        <option value="least">Least typical 25%</option>
      </select>
    </label>
  );
}

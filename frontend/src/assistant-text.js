// All model text is rendered with Vue interpolation. HTML and links stay plain text.
export function inlineText(text) {
  return String(text).split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/g).filter(Boolean).map(part => {
    if (part.startsWith("**") && part.endsWith("**") && part.length > 4)
      return { tag: "strong", text: part.slice(2, -2) };
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2)
      return { tag: "code", text: part.slice(1, -1) };
    return { tag: "span", text: part };
  });
}

export function answerBlocks(value) {
  const blocks = [];
  for (const line of String(value || "").split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    const heading = trimmed.match(/^#{1,6}\s+(.+)$/);
    const list = line.match(/^(\s*)([-*+]\s+|(\d+)[.)、]\s+)(.+)$/);
    if (list) {
      const prior = blocks.at(-1);
      if (list[1] && prior?.items) {
        prior.items.at(-1).children.push(inlineText(list[4]));
        continue;
      }
      const tag = list[3] ? "ol" : "ul";
      const group = prior?.tag === tag ? prior : { tag, start: Number(list[3]) || 1, items: [] };
      if (group !== prior) blocks.push(group);
      group.items.push({ parts: inlineText(list[4]), children: [] });
    } else {
      blocks.push({ tag: heading ? "h3" : "p", parts: inlineText(heading ? heading[1] : trimmed) });
    }
  }
  return blocks;
}

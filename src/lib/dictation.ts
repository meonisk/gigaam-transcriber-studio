export type Mode = "hold" | "toggle" | "auto";

export function stopOnRelease(mode: Mode, duration: number) {
  return mode === "hold" || (mode === "auto" && duration >= 350);
}

export function correctTerms(text: string, rules: string): string {
  for (const line of rules.split("\n")) {
    const split = line.indexOf("=");
    if (split < 1) continue;
    const source = line.slice(0, split).trim();
    if (!source) continue;
    const replacement = line.slice(split + 1).trim();
    const literal = source.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const pattern = new RegExp(`(^|[^\\p{L}\\p{N}])${literal}(?![\\p{L}\\p{N}])`, "giu");
    text = text.replace(pattern, (_, prefix) => prefix + replacement);
  }
  return text.trim();
}

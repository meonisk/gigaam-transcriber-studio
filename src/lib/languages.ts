const names = new Intl.DisplayNames("ru", { type: "language" });

// Keep the recognizer's original identifiers when submitting the request.
// Several TinyASR script and dialect codes are not Intl language tags.
const aliases: Record<string, string> = {
  "ar-Levantine": "арабский (Левант)",
  "ar-Gulf": "арабский (Персидский залив)",
  "ku-Kurmanji": "курдский (курманджи)",
  "ku-Sorani": "курдский (сорани)",
  "no-Bokmål": "норвежский (букмол)",
  "no-Nynorsk": "норвежский (нюнорск)",
  "uz-Latin-Russian": "узбекский (латиница и русский)",
  sr_latn: "сербский (латиница)",
};

export function languageName(code: string): string {
  if (aliases[code]) return aliases[code];
  try { return names.of(code) || code; }
  catch { return code; }
}

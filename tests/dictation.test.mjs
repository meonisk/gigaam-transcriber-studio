import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { languageName } from "../src/lib/languages.ts";
import { correctTerms, stopOnRelease } from "../src/lib/dictation.ts";
import { storeFolder, loadFolder } from "../src/lib/portable.ts";

test("TinyASR uses searchable language names even for model-specific dialect and script codes", () => {
  const { packs } = JSON.parse(readFileSync(new URL("../src-tauri/src/asr/tinyasr.json", import.meta.url), "utf8"));
  assert.equal(packs.length, 38);
  assert.deepEqual(packs[0].languages, ["en", "ru", "uk"]);
  for (const pack of packs) {
    const labels = pack.languages.map(languageName);
    assert.equal(new Set(labels).size, pack.languages.length, pack.pack);
    assert.ok(labels.every(name => name.length > 0));
  }
  assert.equal(languageName("ru"), "русский");
  assert.equal(languageName("no-Bokmål"), "норвежский (букмол)");
  assert.equal(languageName("sr_latn"), "сербский (латиница)");
  assert.equal(languageName("uz-Latin-Russian"), "узбекский (латиница и русский)");
});

test("portable export folders follow the app while outside destinations stay fixed", () => {
  assert.equal(loadFolder(storeFolder("/usb/Studio/export", "/usb/Studio"), "/new/Studio"), "/new/Studio/export");
  assert.equal(loadFolder(storeFolder("E:\\App\\Сохранено", "e:\\app"), "D:\\New"), "D:\\New\\Сохранено");
  assert.equal(storeFolder("/usb/Studio2", "/usb/Studio"), "/usb/Studio2");
  assert.equal(loadFolder("./../outside", "/usb/Studio"), "");
  assert.equal(loadFolder("./", "/new/Studio"), "/new/Studio");
  assert.equal(storeFolder("/usb/Studio/export", ""), "/usb/Studio/export");
});

test("hybrid mode keeps taps active and finishes a hold", () => {
  assert.equal(stopOnRelease("auto", 120), false);
  assert.equal(stopOnRelease("auto", 350), true);
  assert.equal(stopOnRelease("hold", 60), true);
  assert.equal(stopOnRelease("toggle", 6000), false);
});

test("Russian replacements match whole terms and preserve punctuation", () => {
  assert.equal(correctTerms("Гига ам, гига ам. Текст тексты!", "гига ам = GigaAM\nтекст = слова"),
    "GigaAM, GigaAM. слова тексты!");
  assert.equal(correctTerms("C++ и $5!", "C++ = C плюс\n$5 = $500"), "C плюс и $500!");
  assert.equal(correctTerms("тест", "=пусто\nбез знака"), "тест");
});

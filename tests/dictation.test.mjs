import test from "node:test";
import assert from "node:assert/strict";
import { correctTerms, stopOnRelease } from "../src/lib/dictation.ts";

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

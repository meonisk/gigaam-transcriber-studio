import test from "node:test";
import assert from "node:assert/strict";
import { correctTerms, stopOnRelease } from "../src/lib/dictation.ts";
import { storeFolder, loadFolder } from "../src/lib/portable.ts";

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

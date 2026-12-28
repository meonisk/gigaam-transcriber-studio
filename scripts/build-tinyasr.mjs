import { execFileSync } from "node:child_process";
import { copyFileSync, mkdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";

// Keep the independent GPL command-line tool and its corresponding source
// together in every distribution. Only explicitly named inputs are packaged.
const run = (tool, args, opts = {}) => execFileSync(tool, args, {
  stdio: "inherit", windowsHide: true, ...opts,
});
const manifest = "tinyasr-cli/Cargo.toml";
const output = resolve("build/tinyasr");
const exe = process.platform === "win32" ? "tinyasr-cli.exe" : "tinyasr-cli";
mkdirSync(output, { recursive: true });
run("cargo", ["build", "--release", "--locked", "--manifest-path", manifest, "--target-dir", output]);
const binary = join(output, "release", exe);
if (process.argv.includes("--dev")) {
  const data = run("cargo", ["metadata", "--no-deps", "--format-version", "1",
    "--manifest-path", "src-tauri/Cargo.toml"], { stdio: "pipe", encoding: "utf8" });
  const dir = join(JSON.parse(data).target_directory, "debug");
  mkdirSync(dir, { recursive: true });
  copyFileSync(binary, join(dir, exe));
} else {
  const staging = mkdtempSync(join(output, "source-"));
  const src = join(staging, "tinyasr-cli");
  mkdirSync(join(src, "src"), { recursive: true });
  for (const name of ["Cargo.toml", "Cargo.lock", "LICENSE", "README.md", "src/main.rs"]) {
    copyFileSync(join("tinyasr-cli", name), join(src, name));
  }
  run("cargo", ["vendor", "--locked", "--manifest-path", manifest, join(src, "vendor")],
    { stdio: ["ignore", "ignore", "inherit"] });
  mkdirSync(join(src, ".cargo"));
  writeFileSync(join(src, ".cargo/config.toml"),
    '[source.crates-io]\nreplace-with = "vendored"\n[source.vendored]\ndirectory = "vendor"\n');
  run("tar", ["-czf", join(output, "tinyasr-source.tar.gz"), "-C", staging, "tinyasr-cli"]);
  copyFileSync(join(src, "LICENSE"), join(output, "TinyASR-LICENSE.txt"));
}

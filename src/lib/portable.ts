// A custom export directory inside a portable copy must follow the copy.
export function storeFolder(path: string, root: string): string {
  if (!root) return path;
  const windows = root.includes("\\");
  const normalize = (s: string) => windows ? s.toLowerCase().replaceAll("\\", "/") : s;
  if (normalize(path) === normalize(root)) return "./";
  if (!normalize(path).startsWith(normalize(root) + "/")) return path;
  const rest = path.slice(root.length + 1);
  return rest.split(/[\\/]/).includes("..") ? path : "./" + rest;
}

export function loadFolder(value: string, root: string): string {
  if (!value.startsWith("./")) return value;
  const rest = value.slice(2);
  if (!root || rest.split(/[\\/]/).includes("..")) return "";
  return rest ? root + (root.includes("\\") ? "\\" : "/") + rest : root;
}

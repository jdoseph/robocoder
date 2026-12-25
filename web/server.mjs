import { createServer } from "node:http";
import { readFile, realpath, stat } from "node:fs/promises";
import { extname, posix, resolve, sep } from "node:path";

const root = resolve(import.meta.dirname, "..");
const port = Number(process.env.PORT || 4173);
const allowed = ["web", "results", "docs"];
const types = {
  ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json",
  ".mp4": "video/mp4", ".gif": "image/gif", ".png": "image/png", ".woff2": "font/woff2", ".md": "text/plain; charset=utf-8",
};

async function resolveAllowed(rawUrl) {
  const rawPath = (rawUrl || "").split(/[?#]/, 1)[0];
  if (!rawPath || rawPath.includes("\\")) return null;
  let pathname;
  try {
    pathname = decodeURIComponent(new URL(rawUrl, "http://x").pathname);
  } catch {
    return null;
  }
  if (pathname.includes("\\") || pathname.includes("\0")) return null;
  const normalized = posix.normalize(pathname);
  const dir = allowed.find((d) => normalized.startsWith(`/${d}/`));
  if (!dir) return null;
  const rel = normalized.endsWith("/") ? `${normalized}index.html` : normalized;
  const allowedRoot = await realpath(resolve(root, dir));
  const realFile = await realpath(resolve(root, rel.slice(1)));
  if (!realFile.startsWith(allowedRoot + sep)) return null;
  if (!(await stat(realFile)).isFile()) return null;
  return realFile;
}

createServer(async (req, res) => {
  try {
    const file = await resolveAllowed(req.url);
    if (!file) {
      res.writeHead(404).end("not found");
      return;
    }
    const body = await readFile(file);
    res.writeHead(200, { "content-type": types[extname(file)] || "application/octet-stream" }).end(body);
  } catch (err) {
    // the web app reads 404 as "no runs yet", so only a missing file may be 404 (#128)
    if (["ENOENT", "ENOTDIR", "ENAMETOOLONG"].includes(err.code)) res.writeHead(404).end("not found");
    else if (["EACCES", "EPERM"].includes(err.code)) res.writeHead(403).end("forbidden");
    else res.writeHead(500).end("server error");
  }
}).listen(port, () => console.log(`serving /web/, /results/, /docs/ from ${root} on ${port}`));

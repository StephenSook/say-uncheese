import { closeSync, constants, fstatSync, openSync, readSync, writeSync } from "node:fs";

const flags = constants.O_NOFOLLOW | constants.O_NONBLOCK;
const maxBytes = 1024 * 1024;

function checkFile(fd, privateFile) {
  const file = fstatSync(fd);
  if (!file.isFile() || (privateFile && (file.uid !== process.getuid() ||
      file.nlink !== 1 || (file.mode & 0o7777) !== 0o600))) {
    throw new Error("Invalid host file.");
  }
  return file.size;
}

export function readJson(path, privateFile = false) {
  const fd = openSync(path, flags | constants.O_RDONLY);
  try {
    const size = checkFile(fd, privateFile);
    if (size > maxBytes) throw new Error("Host file too large.");
    const bytes = Buffer.alloc(size + 1);
    if (readSync(fd, bytes) !== size) throw new Error("Host file changed.");
    return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes.subarray(0, size)));
  } finally {
    closeSync(fd);
  }
}

export function append(path, row) {
  const fd = openSync(path, flags | constants.O_WRONLY | constants.O_CREAT | constants.O_APPEND, 0o600);
  try {
    checkFile(fd, true);
    const line = Buffer.from(JSON.stringify(row) + "\n");
    if (writeSync(fd, line) !== line.length) throw new Error("Short write.");
  } finally {
    closeSync(fd);
  }
}

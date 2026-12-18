import type { Api } from "../api/client";
import { preparePng } from "../api/png";

export async function upload(api: Api, blob: Blob) {
  const png = await preparePng(blob);
  if (!api.workshop) await api.open();
  await api.putPicture(png);
}

export function uploading() {
  const text = document.createElement("p");
  text.role = "status";
  text.textContent = "Making cards...";
  return text;
}

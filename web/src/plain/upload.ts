import { ApiError, type Api } from "../api/client";
import { preparePng } from "../api/png";

export async function upload(api: Api, blob: Blob, save: () => void) {
  const png = await preparePng(blob);
  if (!api.workshop) await api.open();
  save();
  try {
    await api.putPicture(png);
  } catch (error) {
    // A retry cannot replace a picture the server already accepted.
    if (!(error instanceof ApiError && error.status === 409)) throw error;
  }
}

export function uploading() {
  const text = document.createElement("p");
  text.role = "status";
  text.textContent = "Making cards...";
  return text;
}

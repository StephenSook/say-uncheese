import { ApiError, type Api } from "../api/client";
import { preparePng } from "../api/png";

export function uploader(api: Api, savePending: () => void) {
  // Only this drawing session can retry an upload whose reply was lost.
  let lost: { id: string; png: Blob; digest: Uint8Array } | undefined;
  return async (blob: Blob) => {
    const png = await preparePng(blob);
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", await png.arrayBuffer()));
    const previous = lost;
    const retry = previous && previous.id === api.workshop?.workshop_id &&
      digest.every((byte, i) => byte === previous.digest[i]) ? previous : undefined;
    const attempt = retry ?? { id: (await api.open()).workshop_id, png, digest };
    savePending();
    try {
      await api.putPicture(attempt.png);
    } catch (error) {
      if (error instanceof ApiError && error.status === 0) lost = attempt;
      if (!retry || !(error instanceof ApiError) || error.status !== 409 ||
          error.error !== "wrong_state") throw error;
      const room = await api.receipt().catch(() => undefined);
      if (room?.state !== "picture") throw error;
    }
    lost = undefined;
  };
}

export function uploading() {
  const text = document.createElement("p");
  text.role = "status";
  text.textContent = "Making cards...";
  return text;
}

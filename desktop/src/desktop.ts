// Small bridge for things that differ between the Tauri window and a plain browser tab.
import { api, authFetch } from "./api";
import { filenameFromDisposition } from "./disposition";

export const inTauri = typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

/** Desktop notification: Windows' own notifications in the app, the browser's in a tab. */
export async function notify(title: string, body: string) {
  try {
    if (inTauri) {
      const n = await import("@tauri-apps/plugin-notification");
      let ok = await n.isPermissionGranted();
      if (!ok) ok = (await n.requestPermission()) === "granted";
      if (ok) n.sendNotification({ title, body });
      return;
    }
    if (!("Notification" in window)) return;
    if (Notification.permission === "granted") new Notification(title, { body });
    else if (Notification.permission !== "denied" && (await Notification.requestPermission()) === "granted") new Notification(title, { body });
  } catch { /* a missed notification is not an error */ }
}

/** Saves a file the engine serves (with the signed-in session) under the given name; works in the app window and in a browser. */
export async function downloadFile(path: string, filename: string) {
  const res = await authFetch(path);
  if (!res.ok) {
    let why = "";
    try { why = (await res.json())?.detail ?? ""; } catch { /* not JSON */ }
    throw new Error(why || `Couldn't get the file (${res.status})`);
  }
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = filenameFromDisposition(res.headers.get("Content-Disposition"), filename);
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

/** Saves the Tally XML of a batch as a file. */
export function downloadTallyXml(batchId: number, target: "shadow" | "live") {
  return downloadFile(api.tallyXmlPath(batchId, target), `entryloc-batch-${batchId}-${target === "shadow" ? "copy" : "real"}.xml`);
}

// Small bridge for things that differ between the Tauri window and a plain browser tab.
import { api, authFetch } from "./api";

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

/** Saves the Tally XML of a batch as a file (works in the app window and in a browser). */
export async function downloadTallyXml(batchId: number, target: "shadow" | "live") {
  const res = await authFetch(api.tallyXmlPath(batchId, target));
  if (!res.ok) throw new Error(`Couldn't get the Tally XML (${res.status})`);
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = `entryloc-batch-${batchId}-${target === "shadow" ? "copy" : "real"}.xml`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

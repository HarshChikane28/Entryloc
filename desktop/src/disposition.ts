/** The file name a server asks for in Content-Disposition (RFC 6266): filename* (UTF-8) wins over filename. */
export function filenameFromDisposition(header: string | null | undefined, fallback: string): string {
  if (!header) return fallback;
  const star = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(header);
  if (star) {
    try {
      const name = decodeURIComponent(star[1].trim());
      if (name) return name.replace(/[\\/]/g, "_");
    } catch { /* fall through to the plain name */ }
  }
  const plain = /filename\s*=\s*"([^"]*)"/i.exec(header) ?? /filename\s*=\s*([^;]+)/i.exec(header);
  const name = plain?.[1]?.trim();
  return name ? name.replace(/[\\/]/g, "_") : fallback;
}

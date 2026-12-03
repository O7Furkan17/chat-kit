// U+202A–U+202E are bidi embeddings and overrides, U+2066–U+2069 isolates.
const BIDI_CONTROLS = /[\u202A-\u202E\u2066-\u2069]/g;

/**
 * Removes bidi override and isolate characters, which CONTRACT.md §2.8 rule 4
 * requires before a label or summary is displayed.
 *
 * @param text - A label or summary from the wire.
 * @returns The text without bidi controls.
 */
export function stripBidiControls(text: string): string {
  return text.replace(BIDI_CONTROLS, '');
}

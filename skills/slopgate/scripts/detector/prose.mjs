// slopgate — shared prose-line extraction and sentence splitting, used by
// both cadence.mjs and signature.mjs. Was originally duplicated (each had
// its own naive `.split(SENTENCE_BOUNDARY)`); consolidated 2026-08-04 after
// signature.mjs's copy missed cadence.mjs's hardening and flagged bare
// citation markers like `[linear-filters]` as their own "sentence".

export const SENTENCE_BOUNDARY = /(?<=[.!?])\s+/;
export const WORD = /\b[\w'-]+\b/g;

// `text` is expected to have already passed through strip.mjs's
// stripNonProse, which blanks non-prose spans (inline code, paths, quotes)
// to same-length whitespace so callers needing character offsets stay
// valid. Rules operating on WORDS (not offsets) need real prose lines, so
// this drops: headings, list items, table-row remnants, legend/arrow
// fragments, lines carrying a blanked (stripped) span, and short non-
// sentence fragments with no terminator.
const BLANKED_SPAN = /\s{3,}/;
// A trailing bare citation marker ("[linear-filters]", "[1]") is not part
// of the sentence — strip it before checking if content remains.
const TRAILING_CITATION_MARKER = /(?:\s*\[[\w-]+\])+\s*$/;

function extractProseParts(text) {
  const lines = text.split('\n');
  const prose = [];
  let offset = 0;
  for (const line of lines) {
    const lineOffset = offset;
    offset += line.length + 1;
    let trimmed = line.trim();
    if (!trimmed) continue;
    if (/^#{1,6}\s/.test(trimmed)) continue; // heading
    if (/^[-*+]\s/.test(trimmed)) continue; // bullet list item
    if (/^\d+[.)]\s/.test(trimmed)) continue; // numbered list item
    if (trimmed.includes('|')) continue; // table row remnant
    if (trimmed.includes('→') || trimmed.includes('->')) continue; // legend/arrow fragment
    if (BLANKED_SPAN.test(trimmed)) continue; // line contains a blanked (stripped) span
    trimmed = trimmed.replace(TRAILING_CITATION_MARKER, '').trim();
    if (!trimmed) continue; // was ONLY a citation marker — not a sentence
    if (/^\[[\w-]+\]/.test(trimmed)) continue; // reference-link-shaped line remnant
    if (!/[.!?]$/.test(trimmed) && trimmed.length < 40) continue; // short non-sentence fragment
    prose.push({ text: trimmed, index: lineOffset + line.indexOf(trimmed) });
  }
  return prose;
}

export function extractProseLines(text) {
  return extractProseParts(text).map((part) => part.text).join(' ');
}

export function wordCount(sentence) {
  return (sentence.match(WORD) || []).length;
}

// Real sentences carry signal; short labels/status markers ("Not
// pushed.", "**executed**.") do not — these fragments cluster at
// near-identical (tiny) length purely because they're all short labels,
// manufacturing false statistics for any rule that measures sentence shape.
export const MIN_WORDS_PER_SENTENCE = 5;

// Each sentence with the place in `text` where it starts, so that a finding can name its line.
export function splitSentencesWithOffsets(text) {
  const parts = extractProseParts(text);
  const prose = parts.map((part) => part.text).join(' ');
  let from = 0, part = 0, partStart = 0;
  const sentences = [];
  for (const raw of prose.split(SENTENCE_BOUNDARY)) {
    const at = prose.indexOf(raw, from);
    from = at + raw.length;
    const sentence = raw.trim();
    // drop trailing fragments with no terminator, and short labels
    if (!/[.!?]$/.test(sentence) || wordCount(sentence) < MIN_WORDS_PER_SENTENCE) continue;
    const start = at + raw.indexOf(sentence);
    while (part + 1 < parts.length && start >= partStart + parts[part].text.length + 1) {
      partStart += parts[part].text.length + 1;
      part++;
    }
    sentences.push({ sentence, index: parts[part].index + start - partStart });
  }
  return sentences;
}

export function splitSentences(text) {
  return splitSentencesWithOffsets(text).map((row) => row.sentence);
}

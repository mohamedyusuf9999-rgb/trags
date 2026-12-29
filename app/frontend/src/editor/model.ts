import { Fragment, Node as PMNode, Schema, Slice } from 'prosemirror-model';
import type { TagToken, Token } from '../types';
import { tagDisplay } from '../utils';

export type TagRejectionReason = 'protected' | 'nesting';

/**
 * ProseMirror schema for a target segment.
 *
 * A document is one paragraph containing text and atomic `tag` nodes. Tag
 * nodes carry the original backend token and are rendered by a non-editable,
 * draggable NodeView. A transaction filter (in TargetEditor) rejects any
 * transaction that would add, remove, duplicate or change a tag node, or that
 * would leave container tags improperly nested. Moving existing tags (drag and
 * drop or keyboard) is allowed; text can be edited freely.
 */
export const editorSchema = new Schema({
  nodes: {
    doc: { content: 'paragraph' },
    paragraph: {
      content: 'inline*',
      group: 'block',
      parseDOM: [{ tag: 'p' }],
      toDOM() {
        return ['p', 0];
      },
    },
    text: { group: 'inline' },
    tag: {
      inline: true,
      group: 'inline',
      atom: true,
      selectable: true,
      draggable: true,
      attrs: { token: {} },
      toDOM(node) {
        const token = node.attrs.token as TagToken;
        return [
          'span',
          {
            class: 'pm-tag',
            'data-raw': token.raw,
            contenteditable: 'false',
            draggable: 'true',
            dir: 'ltr',
            title: token.raw,
          },
          tagDisplay(token),
        ];
      },
    },
  },
  marks: {},
});

function cloneTag(token: TagToken): TagToken {
  return {
    ...token,
    kind: 'tag',
    attrs: { ...(token.attrs ?? {}) },
  };
}

export function tokensToDoc(tokens: Token[]): PMNode {
  const inline: PMNode[] = [];
  for (const token of tokens) {
    if (token.kind === 'text') {
      if (token.text.length > 0) inline.push(editorSchema.text(token.text));
    } else {
      inline.push(editorSchema.nodes.tag.create({ token: cloneTag(token) }));
    }
  }
  const paragraph = editorSchema.nodes.paragraph.create(null, inline);
  return editorSchema.nodes.doc.create(null, [paragraph]);
}

export function docToTokens(doc: PMNode): Token[] {
  const out: Token[] = [];
  const pushText = (text: string) => {
    if (!text) return;
    const last = out[out.length - 1];
    if (last && last.kind === 'text') {
      last.text += text;
    } else {
      out.push({ kind: 'text', text });
    }
  };
  doc.descendants((node) => {
    if (node.isText) {
      pushText(node.text ?? '');
      return false;
    }
    if (node.type.name === 'tag') {
      out.push(cloneTag(node.attrs.token as TagToken));
    }
    return true;
  });
  return out;
}

/** Canonical text/tag sequence used for dirty checks and equality. */
export function canonicalTokens(tokens: Token[]): string {
  const parts: Array<[string, string]> = [];
  for (const token of tokens) {
    if (token.kind === 'text') {
      if (!token.text) continue;
      const last = parts[parts.length - 1];
      if (last && last[0] === 'text') {
        last[1] += token.text;
      } else {
        parts.push(['text', token.text]);
      }
    } else {
      parts.push(['tag', token.raw]);
    }
  }
  return JSON.stringify(parts);
}

/**
 * Complete identity of one tag token matching the backend's tag_identity():
 * raw markup, name, role, sorted attrs, code flag and namespace. It never
 * contains anything editable in the UI, but it lets the guard prove that the
 * exact same tag tokens survived a transaction.
 */
export function tagKey(token: TagToken): string {
  const attrs = Object.entries(token.attrs ?? {}).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  return JSON.stringify([
    token.raw ?? '',
    token.name ?? '',
    token.role ?? '',
    token.code ? 1 : 0,
    attrs,
    token.ns ?? null,
  ]);
}

/** Sorted multiset of tag identities in a document (order-independent). */
export function tagMultiset(doc: PMNode): string[] {
  const keys: string[] = [];
  doc.descendants((node) => {
    if (node.type.name === 'tag') {
      keys.push(tagKey(node.attrs.token as TagToken));
    }
    return true;
  });
  return keys.sort();
}

/** Ordered raw tags in a document (for presentation/debugging). */
export function tagOrder(doc: PMNode): string[] {
  const raws: string[] = [];
  doc.descendants((node) => {
    if (node.type.name === 'tag') {
      raws.push(String((node.attrs.token as TagToken).raw ?? ''));
    }
    return true;
  });
  return raws;
}

/**
 * Name of a container start-tag fragment such as ``<g id="1">``; returns null
 * for complete elements (``<ph>x</ph>``, ``<x/>``, ``<bpt>..</bpt>``),
 * closing tags, comments and processing instructions.
 */
function openFragmentName(raw: string): string | null {
  if (!raw.startsWith('<') || raw.startsWith('</') || raw.startsWith('<!') || raw.startsWith('<?')) {
    return null;
  }
  let quote: string | null = null;
  for (let i = 1; i < raw.length; i += 1) {
    const ch = raw[i];
    if (quote) {
      if (ch === quote) quote = null;
    } else if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === '>') {
      // A '>' before the very end means this token is a complete element
      // (e.g. <ph>code</ph> or <bpt>..</bpt>), not an open container tag.
      if (i !== raw.length - 1) return null;
      const body = raw.slice(0, i).trimEnd();
      if (body.endsWith('/')) return null; // self-closing container
      const match = /^<\s*([A-Za-z_][\w:.-]*)/.exec(raw);
      return match ? match[1] : null;
    }
  }
  return null;
}

const CLOSE_TAG_RE = /^<\/\s*([A-Za-z_][\w:.-]*)\s*>$/;

/**
 * True when container tags in the document are properly nested (every
 * closing tag matches the most recent unclosed opening tag). Leaf elements,
 * comments and processing instructions are self-contained and never affect
 * nesting.
 */
export function tagsWellNested(doc: PMNode): boolean {
  const stack: string[] = [];
  let valid = true;
  doc.descendants((node) => {
    if (!valid) return false;
    if (node.type.name !== 'tag') return true;
    const raw = String((node.attrs.token as TagToken).raw ?? '');
    if (raw.startsWith('</')) {
      const match = CLOSE_TAG_RE.exec(raw);
      if (!match || stack.length === 0 || stack[stack.length - 1] !== match[1]) {
        valid = false;
        return false;
      }
      stack.pop();
      return false;
    }
    const opened = openFragmentName(raw);
    if (opened) stack.push(opened);
    return false;
  });
  return valid && stack.length === 0;
}

/**
 * Pasted content is reduced to plain text so inline tag chips can never be
 * duplicated or imported from the clipboard. Newlines stay inside the text.
 */
export function plainTextSlice(text: string): Slice {
  const clean = text.replace(/\r\n?/g, '\n');
  const content = clean.length > 0 ? editorSchema.text(clean) : null;
  const paragraph = editorSchema.nodes.paragraph.create(null, content);
  return Slice.maxOpen(Fragment.from(paragraph));
}

import { Fragment, type Node as PMNode } from 'prosemirror-model';
import { NodeSelection, type EditorState, type Transaction } from 'prosemirror-state';
import { closeHistory } from 'prosemirror-history';
import type { EditorView } from 'prosemirror-view';
import type { TagToken } from '../types';

export interface TagSelectionInfo {
  token: TagToken;
  /** 1-based position of the selected tag among all tags in the segment. */
  index: number;
  total: number;
}

const WORD_CHAR = /[\p{L}\p{N}]/u;
const WORD_JOIN = /[\p{L}\p{N}\p{M}'’]/u;

/** Start index of the last word-like chunk in ``text`` (0 if none). */
function boundaryBefore(text: string): number {
  let i = text.length;
  while (i > 0 && !WORD_CHAR.test(text[i - 1])) i -= 1;
  if (i === 0) return 0;
  while (i > 0 && WORD_JOIN.test(text[i - 1])) i -= 1;
  return i;
}

/** End index of the first word-like chunk in ``text`` (len if none). */
function boundaryAfter(text: string): number {
  let i = 0;
  while (i < text.length && !WORD_CHAR.test(text[i])) i += 1;
  if (i === text.length) return text.length;
  while (i < text.length && WORD_JOIN.test(text[i])) i += 1;
  return i;
}

export function selectedTagPos(state: EditorState): number | null {
  const sel = state.selection;
  if (sel instanceof NodeSelection && sel.node.type.name === 'tag') return sel.from;
  return null;
}

/** Details about the selected tag chip, or null when no tag is selected. */
export function tagSelectionInfo(state: EditorState): TagSelectionInfo | null {
  const sel = state.selection;
  if (!(sel instanceof NodeSelection) || sel.node.type.name !== 'tag') return null;
  let index = 0;
  let total = 0;
  state.doc.descendants((node, pos) => {
    if (node.type.name === 'tag') {
      total += 1;
      if (pos === sel.from) index = total;
    }
    return true;
  });
  if (index === 0) return null;
  return { token: sel.node.attrs.token as TagToken, index, total };
}

/**
 * Build the transaction that moves the selected tag chip one word earlier
 * (-1) or later (+1) in the segment's logical text order. Text characters keep
 * their order; the tag jumps across the neighbouring word or adjacent tag.
 * Returns null when no tag is selected or the tag is already at that edge.
 */
export function buildTagMoveTransaction(
  state: EditorState,
  direction: -1 | 1,
): Transaction | null {
  const sel = state.selection;
  if (!(sel instanceof NodeSelection) || sel.node.type.name !== 'tag') return null;
  const $pos = state.doc.resolve(sel.from);
  const parent = $pos.parent;
  if (!parent.isTextblock) return null;
  const index = $pos.index();
  const children: PMNode[] = [];
  parent.forEach((child) => children.push(child));
  const tagNode = children[index];
  if (!tagNode || tagNode.type.name !== 'tag') return null;
  const adjacent = index + direction;
  if (adjacent < 0 || adjacent >= children.length) return null; // already at the edge
  const neighbor = children[adjacent];
  let next: PMNode[];

  if (neighbor.type.name === 'tag') {
    next = children.slice();
    next[index] = neighbor;
    next[adjacent] = tagNode;
  } else if (neighbor.isText) {
    const text = neighbor.text ?? '';
    const makeText = (value: string) => neighbor.type.schema.text(value, neighbor.marks);
    if (direction < 0) {
      const cut = boundaryBefore(text);
      if (cut <= 0 || cut >= text.length) {
        // No internal word boundary: swap the tag with the whole text node.
        next = children.slice();
        next[index - 1] = tagNode;
        next[index] = neighbor;
      } else {
        const before = text.slice(0, cut);
        const after = text.slice(cut);
        next = children.slice(0, index - 1);
        if (before) next.push(makeText(before));
        next.push(tagNode);
        if (after) next.push(makeText(after));
        next.push(...children.slice(index + 1));
      }
    } else {
      const cut = boundaryAfter(text);
      if (cut <= 0 || cut >= text.length) {
        next = children.slice();
        next[index] = neighbor;
        next[index + 1] = tagNode;
      } else {
        const before = text.slice(0, cut);
        const after = text.slice(cut);
        next = children.slice(0, index);
        if (before) next.push(makeText(before));
        next.push(tagNode);
        if (after) next.push(makeText(after));
        next.push(...children.slice(index + 2));
      }
    }
  } else {
    return null;
  }

  const movedIndex = next.indexOf(tagNode);
  if (movedIndex < 0) return null;
  const parentStart = $pos.start();
  let newPos = parentStart;
  for (let i = 0; i < movedIndex; i += 1) newPos += next[i].nodeSize;

  // Replace only the paragraph's inline content; total size is unchanged, so
  // the computed position addresses the moved tag in the new document.
  const tr = state.tr.replaceWith(
    parentStart,
    parentStart + parent.content.size,
    Fragment.from(next),
  );
  tr.setSelection(NodeSelection.create(tr.doc, newPos));
  // Every move gets its own undo step, even when a user repeats Alt+Arrow
  // quickly; otherwise rapid moves would collapse into one history event.
  return closeHistory(tr);
}

/**
 * Move the selected tag chip one word earlier (-1) or later (+1).
 * Returns false when no tag chip is selected (so the key is not swallowed).
 */
export function moveSelectedTag(view: EditorView, direction: -1 | 1): boolean {
  const { state } = view;
  const sel = state.selection;
  if (!(sel instanceof NodeSelection) || sel.node.type.name !== 'tag') return false;
  const tr = buildTagMoveTransaction(state, direction);
  if (tr) view.dispatch(tr.scrollIntoView());
  view.focus();
  return true;
}

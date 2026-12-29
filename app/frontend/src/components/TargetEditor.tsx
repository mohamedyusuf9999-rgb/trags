import { useEffect, useRef, useState } from 'react';
import type { Node as PMNode } from 'prosemirror-model';
import { EditorState, Plugin, type Command } from 'prosemirror-state';
import { EditorView, type NodeView } from 'prosemirror-view';
import { history, redo, undo } from 'prosemirror-history';
import { keymap } from 'prosemirror-keymap';
import type { TagToken, Token } from '../types';
import { tagDisplay } from '../utils';
import {
  docToTokens,
  plainTextSlice,
  tagMultiset,
  tagsWellNested,
  tokensToDoc,
  type TagRejectionReason,
} from '../editor/model';
import { moveSelectedTag, tagSelectionInfo, type TagSelectionInfo } from '../editor/move';

interface TargetEditorProps {
  /** Changing this key recreates the editor (new segment, saved version or reset). */
  editorKey: string;
  tokens: Token[];
  editable: boolean;
  dir: 'rtl' | 'ltr';
  label: string;
  onChange: (tokens: Token[]) => void;
  onTagRejected: (reason: TagRejectionReason) => void;
}

/**
 * Atomic, non-editable chip for an inline tag or placeholder. Tag chips are
 * movable: they are draggable, can be selected with a click, and offer a small
 * move toolbar + Alt+Arrow shortcuts while selected. Their markup is opaque.
 */
class TagNodeView implements NodeView {
  dom: HTMLElement;
  private raw: string;

  constructor(node: PMNode) {
    const token = node.attrs.token as TagToken;
    this.raw = token.raw;
    const el = document.createElement('span');
    el.className = `pm-tag pm-tag-${token.role || 'raw'}${token.code ? ' pm-tag-code' : ''}`;
    el.setAttribute('contenteditable', 'false');
    el.setAttribute('dir', 'ltr');
    el.setAttribute('draggable', 'true');
    el.setAttribute('data-raw', token.raw);
    el.setAttribute(
      'aria-label',
      `Inline tag ${tagDisplay(token)}: drag to move, or select and use Alt+Arrow keys`,
    );
    el.title = `${token.raw}\nInline tag: drag to move it, or click to select it and use Alt+Arrow keys (or the Move buttons). Its markup cannot be edited, removed, duplicated or changed.`;
    const grip = document.createElement('span');
    grip.className = 'pm-tag-grip';
    grip.setAttribute('aria-hidden', 'true');
    const gripIcon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    gripIcon.setAttribute('viewBox', '0 0 16 16');
    gripIcon.setAttribute('width', '12');
    gripIcon.setAttribute('height', '12');
    gripIcon.setAttribute('fill', 'none');
    gripIcon.setAttribute('stroke', 'currentColor');
    gripIcon.setAttribute('stroke-width', '1.6');
    gripIcon.setAttribute('stroke-linecap', 'round');
    gripIcon.setAttribute('stroke-linejoin', 'round');
    gripIcon.setAttribute('focusable', 'false');
    const gripPath = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    gripPath.setAttribute('d', 'M3 8h10M5.5 5.5 3 8l2.5 2.5M10.5 5.5 13 8l-2.5 2.5');
    gripIcon.appendChild(gripPath);
    grip.appendChild(gripIcon);
    el.appendChild(grip);
    const label = document.createElement('span');
    label.className = 'pm-tag-label';
    label.textContent = tagDisplay(token);
    el.appendChild(label);
    this.dom = el;
  }

  update(node: PMNode): boolean {
    if (node.type.name !== 'tag') return false;
    const token = node.attrs.token as TagToken;
    return token.raw === this.raw;
  }

  ignoreMutation(): boolean {
    return true;
  }
  // No stopEvent() override: ProseMirror must receive mouse, drag and drop
  // events on the chip so it can be selected and repositioned.
}

export function TargetEditor(props: TargetEditorProps) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const viewRef = useRef<EditorView | null>(null);
  const [selectionInfo, setSelectionInfo] = useState<TagSelectionInfo | null>(null);
  const lastSelectionKey = useRef('');
  const callbacks = useRef({
    onChange: props.onChange,
    onTagRejected: props.onTagRejected,
    onSelectionChange: (_info: TagSelectionInfo | null) => {},
  });
  callbacks.current.onChange = props.onChange;
  callbacks.current.onTagRejected = props.onTagRejected;
  callbacks.current.onSelectionChange = (info: TagSelectionInfo | null) => {
    const key = info ? `${info.token.raw}\u0001${info.index}\u0001${info.total}` : '';
    if (key === lastSelectionKey.current) return;
    lastSelectionKey.current = key;
    setSelectionInfo(info);
  };

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    host.innerHTML = '';
    callbacks.current.onSelectionChange(null);

    const guard = new Plugin({
      filterTransaction(tr) {
        if (!tr.docChanged) return true;
        const before = tagMultiset(tr.before);
        const after = tagMultiset(tr.doc);
        if (
          before.length !== after.length ||
          before.some((key, index) => key !== after[index])
        ) {
          callbacks.current.onTagRejected('protected');
          return false;
        }
        if (!tagsWellNested(tr.doc)) {
          callbacks.current.onTagRejected('nesting');
          return false;
        }
        return true;
      },
      props: {
        transformPasted(slice, view) {
          // An in-editor drag of a tag chip is a move of that exact node; do
          // not flatten it to text. Everything pasted or dragged in from the
          // outside is reduced to plain text so tag chips can never be
          // duplicated or imported from the clipboard.
          if (view.dragging) return slice;
          const text = slice.content.textBetween(0, slice.content.size, '\n', '\n');
          return plainTextSlice(text);
        },
      },
    });

    const moveKey = (direction: -1 | 1): Command => (_state, _dispatch, view) => {
      if (!view || !props.editable) return false;
      return moveSelectedTag(view, direction);
    };
    // In RTL text the reading direction runs right-to-left, so the physical
    // right arrow moves a tag earlier in the text and the left arrow later.
    const earlierKey = props.dir === 'rtl' ? 'Alt-ArrowRight' : 'Alt-ArrowLeft';
    const laterKey = props.dir === 'rtl' ? 'Alt-ArrowLeft' : 'Alt-ArrowRight';

    const historyPlugin = history();
    const keymapPlugin = keymap({
      'Mod-z': undo,
      'Shift-Mod-z': redo,
      'Mod-y': redo,
      [earlierKey]: moveKey(-1),
      [laterKey]: moveKey(1),
      // A segment is one paragraph: pasted newlines stay as text, Enter is inert.
      Enter: () => true,
      'Shift-Enter': () => true,
    });

    const state = EditorState.create({
      doc: tokensToDoc(props.tokens),
      plugins: [historyPlugin, keymapPlugin, guard],
    });

    const view = new EditorView(host, {
      state,
      editable: () => props.editable,
      nodeViews: {
        tag: (node) => new TagNodeView(node),
      },
      attributes: {
        class: 'target-editor-pm',
        dir: props.dir,
        lang: props.dir === 'rtl' ? 'ar' : 'en',
        spellcheck: 'false',
        autocorrect: 'off',
        autocapitalize: 'off',
        translate: 'no',
        role: 'textbox',
        'aria-multiline': 'true',
        'aria-label': props.label,
      },
      dispatchTransaction(transaction) {
        const previous = view.state;
        const next = previous.apply(transaction);
        view.updateState(next);
        if (next.doc !== previous.doc) {
          callbacks.current.onChange(docToTokens(next.doc));
        }
        callbacks.current.onSelectionChange(tagSelectionInfo(next));
      },
    });
    viewRef.current = view;

    return () => {
      viewRef.current = null;
      view.destroy();
    };
    // The editor is intentionally recreated only when editorKey changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.editorKey]);

  const hintEarlier = props.dir === 'rtl' ? 'Alt+→' : 'Alt+←';
  const hintLater = props.dir === 'rtl' ? 'Alt+←' : 'Alt+→';

  return (
    <div className="target-editor-wrap">
      <div className="target-editor-host" ref={hostRef} />
      {props.editable && selectionInfo ? (
        <div className="tag-move-bar" role="group" aria-label="Move selected inline tag">
          <span className="tag-move-label">
            Tag {selectionInfo.index} of {selectionInfo.total}:{' '}
            <code dir="ltr">{tagDisplay(selectionInfo.token)}</code>
          </span>
          <button
            type="button"
            className="btn btn-small"
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => {
              if (viewRef.current) moveSelectedTag(viewRef.current, -1);
            }}
            title={`Move this tag one word earlier in the text (${hintEarlier})`}
          >
            Move earlier
          </button>
          <button
            type="button"
            className="btn btn-small"
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => {
              if (viewRef.current) moveSelectedTag(viewRef.current, 1);
            }}
            title={`Move this tag one word later in the text (${hintLater})`}
          >
            Move later
          </button>
          <span className="muted tag-move-tip">
            Drag the chip to place it precisely · {hintEarlier} earlier · {hintLater} later
          </span>
        </div>
      ) : null}
    </div>
  );
}

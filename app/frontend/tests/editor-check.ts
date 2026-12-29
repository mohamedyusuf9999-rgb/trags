/**
 * Deterministic, DOM-free checks for the target editor model and tag-move
 * commands. Run with `npm run test:editor` (bundled by the Vite-bundled
 * esbuild and executed by Node). No network, no jsdom.
 */
import type { Node as PMNode } from 'prosemirror-model';
import { NodeSelection, EditorState, type Transaction } from 'prosemirror-state';
import { history, undo, redo } from 'prosemirror-history';
import type { TagToken, Token } from '../src/types';
import {
  canonicalTokens,
  docToTokens,
  editorSchema,
  plainTextSlice,
  tagMultiset,
  tagsWellNested,
  tokensToDoc,
  type TagRejectionReason,
} from '../src/editor/model';
import {
  buildTagMoveTransaction,
  selectedTagPos,
  tagSelectionInfo,
} from '../src/editor/move';

let passed = 0;
function check(condition: unknown, message: string): asserts condition {
  if (!condition) throw new Error('FAILED: ' + message);
  passed += 1;
}
function eq(actual: unknown, expected: unknown, message: string): void {
  const a = JSON.stringify(actual);
  const e = JSON.stringify(expected);
  if (a !== e) throw new Error(`FAILED: ${message}\n  actual:   ${a}\n  expected: ${e}`);
  passed += 1;
}

function text(value: string): Token {
  return { kind: 'text', text: value };
}
function tag(
  name: string,
  raw: string,
  role: string,
  attrs: Record<string, string> = {},
  code = true,
  ns: string | null = null,
): TagToken {
  return { kind: 'tag', name, raw, role, attrs, code, ns };
}
function selectTag(state: EditorState, index: number): EditorState {
  let seen = 0;
  let target = -1;
  state.doc.descendants((node, pos) => {
    if (node.type.name === 'tag') {
      if (seen === index) target = pos;
      seen += 1;
    }
    return true;
  });
  check(target >= 0, `tag ${index} exists`);
  return state.apply(state.tr.setSelection(NodeSelection.create(state.doc, target)));
}
function guardedApply(
  state: EditorState,
  tr: Transaction,
): { ok: boolean; reason: TagRejectionReason | null; state: EditorState } {
  if (!tr.docChanged) return { ok: true, reason: null, state: state.apply(tr) };
  const before = tagMultiset(tr.before);
  const after = tagMultiset(tr.doc);
  if (before.length !== after.length || before.some((key, i) => key !== after[i])) {
    return { ok: false, reason: 'protected', state };
  }
  if (!tagsWellNested(tr.doc)) return { ok: false, reason: 'nesting', state };
  return { ok: true, reason: null, state: state.apply(tr) };
}
function doc(tokens: Token[]): PMNode {
  return tokensToDoc(tokens);
}
function rawsOf(tokens: Token[]): string[] {
  return tokens.filter((t): t is TagToken => t.kind === 'tag').map((t) => t.raw);
}
function textOf(tokens: Token[]): string {
  return tokens.map((t) => (t.kind === 'text' ? t.text : '')).join('');
}

const G_OPEN = tag('g', '<g id="1">', 'open', { id: '1' });
const G_CLOSE = tag('g', '</g>', 'close', { id: '1' });
const X2 = tag('x', '<x id="2"/>', 'single', { id: '2' });
const X1 = tag('x', '<x id="1"/>', 'single', { id: '1' });

// ---------------------------------------------------------------------------
// Model: token <-> doc round trip, identity, nesting
// ---------------------------------------------------------------------------
{
  const tokens: Token[] = [
    text('اضغط '),
    X2,
    text(' ثم افتح '),
    G_OPEN,
    text('الإعدادات'),
    G_CLOSE,
    text('.'),
  ];
  const round = docToTokens(tokensToDoc(tokens));
  eq(round, tokens, 'tokens -> doc -> tokens is lossless');
  // Returned tags are cloned, so editing the source token never mutates the doc.
  const d = tokensToDoc(tokens);
  (tokens[1] as TagToken).attrs.id = 'mutated';
  eq((docToTokens(d)[1] as TagToken).attrs, { id: '2' }, 'doc owns cloned tag metadata');

  const orderA = tagMultiset(doc(tokens));
  const reordered = doc([
    text('اضغط '),
    G_OPEN,
    text(' ثم افتح '),
    X2,
    text('الإعدادات'),
    G_CLOSE,
    text('.'),
  ]);
  eq(tagMultiset(reordered), orderA, 'tag multiset ignores order');
  check(tagMultiset(doc(tokens)).length === 3, 'three tags counted');

  const dup = doc([...tokens, X2]);
  check(
    JSON.stringify(tagMultiset(dup)) !== JSON.stringify(orderA),
    'duplicating a tag changes the multiset',
  );
  const missing = doc(tokens.filter((t) => t !== G_CLOSE));
  check(
    JSON.stringify(tagMultiset(missing)) !== JSON.stringify(orderA),
    'removing a tag changes the multiset',
  );
  const changedMeta: Token[] = tokens.map((t) =>
    t === X2 ? { ...X2, attrs: { id: '9' } } : t,
  );
  check(
    JSON.stringify(tagMultiset(doc(changedMeta))) !== JSON.stringify(orderA),
    'metadata change alters tag identity',
  );
  const changedRaw: Token[] = tokens.map((t) =>
    t === X2 ? { ...X2, raw: '<x id="2" />' } : t,
  );
  check(
    JSON.stringify(tagMultiset(doc(changedRaw))) !== JSON.stringify(orderA),
    'raw byte change alters tag identity',
  );
  check(
    canonicalTokens(tokens) !== canonicalTokens([...tokens].reverse()),
    'canonical token sequence is order-sensitive',
  );
}

{
  // Valid and invalid nesting, including complete elements, comments, PI and
  // prefixed container tags.
  check(tagsWellNested(doc([G_OPEN, text('a'), X2, G_CLOSE])), 'valid nested doc');
  check(tagsWellNested(doc([text('a'), X2, G_OPEN, text('b'), G_CLOSE])), 'moved leaf');
  check(tagsWellNested(doc([G_OPEN, G_CLOSE, text('a')])), 'empty container');
  check(tagsWellNested(doc([G_OPEN, G_OPEN, text('a'), G_CLOSE, G_CLOSE])), 'nested same names');
  const ph = tag('ph', '<ph id="1">code</ph>', 'single', { id: '1' });
  const bpt = tag('bpt', '<bpt id="1">[b]</bpt>', 'open', { id: '1' });
  const ept = tag('ept', '<ept id="1">[/b]</ept>', 'close', { id: '1' });
  const comment = tag('#comment', '<!-- c -->', 'raw', {}, false);
  const pi = tag('#pi', '<?pi data?>', 'raw', {}, false);
  check(
    tagsWellNested(doc([ept, text('x'), bpt, ph, comment, pi])),
    'complete elements and raw tokens are self-contained',
  );
  const prefOpen = tag('g', '<xlf:g id="1">', 'open', { id: '1' });
  const prefClose = tag('g', '</xlf:g>', 'close', { id: '1' });
  check(tagsWellNested(doc([prefOpen, text('x'), prefClose])), 'prefixed container tags');
  check(!tagsWellNested(doc([G_CLOSE, text('a'), G_OPEN])), 'closing before opening is invalid');
  check(!tagsWellNested(doc([G_OPEN, text('a')])), 'unclosed container is invalid');
  check(!tagsWellNested(doc([G_OPEN, tag('mrk', '</mrk>', 'close'), text('x'), G_CLOSE])), 'mismatched close');
  check(!tagsWellNested(doc([prefOpen, text('x'), G_CLOSE])), 'prefix must match');
  check(!tagsWellNested(doc([G_CLOSE])), 'lone closing tag');
}

{
  // Pasted content is always plain text, never tag nodes.
  const slice = plainTextSlice('a\nb');
  let hasTag = false;
  slice.content.descendants((node) => {
    if (node.type.name === 'tag') hasTag = true;
    return true;
  });
  check(!hasTag, 'plain text slice never contains tag nodes');
  const pasted = EditorState.create({ doc: doc([text('مرحبا'), X2]), schema: editorSchema });
  const tr = pasted.tr.replaceSelection(plainTextSlice('X\nY'));
  const res = guardedApply(pasted, tr);
  check(res.ok, 'pasting text is allowed');
  eq(rawsOf(docToTokens(res.state.doc)), ['<x id="2"/>'], 'paste keeps tags intact');
  check(textOf(docToTokens(res.state.doc)).includes('X\nY'), 'text stored as text');
}

// ---------------------------------------------------------------------------
// Guard simulation (mirrors the plugin in TargetEditor.tsx)
// ---------------------------------------------------------------------------
{
  const tokens: Token[] = [text('مرحبا '), X2, G_OPEN, text('الإعدادات'), G_CLOSE, text('.')];
  const state = EditorState.create({ doc: doc(tokens) });
  const xPos = 1 + 'مرحبا '.length;
  const gOpenPos = xPos + 1;
  const gClosePos = gOpenPos + 1 + 'الإعدادات'.length;
  // Deleting the selected tag is refused.
  const del = state.tr.delete(xPos, xPos + 1);
  const delRes = guardedApply(state, del);
  check(!delRes.ok && delRes.reason === 'protected', 'deleting a tag is rejected');

  // Duplicating the tag via insert is refused.
  const xNode = state.doc.nodeAt(xPos)!;
  const add = state.tr.insert(xPos + 1, xNode);
  const addRes = guardedApply(state, add);
  check(!addRes.ok && addRes.reason === 'protected', 'duplicating a tag is rejected');

  // Replacing tag text content via typing around it is allowed.
  const typing = guardedApply(
    state,
    state.tr.insertText('!', 1 + 0, 1 + 0),
  );
  check(typing.ok, 'text edits are allowed');
  check(typing.state.doc.content.size === state.doc.content.size + 1, 'text inserted');

  // Moving <x/> after the closing </g> is a valid drop: multiset intact, nested.
  let moveTr = state.tr.delete(xPos, xPos + 1);
  const afterClose = moveTr.mapping.map(gClosePos + 1);
  moveTr = moveTr.insert(afterClose, xNode);
  const moved = guardedApply(state, moveTr);
  check(moved.ok, 'valid drag-drop transaction is allowed');
  eq(
    rawsOf(docToTokens(moved.state.doc)),
    ['<g id="1">', '</g>', '<x id="2"/>'],
    'dropped tag keeps byte-exact raw markup',
  );
  eq(
    textOf(docToTokens(moved.state.doc)),
    'مرحبا الإعدادات.',
    'dropped tag does not add or drop text',
  );

  // Moving <x/> inside <g> right after its opening is also valid.
  let insideTr = state.tr.delete(xPos, xPos + 1);
  insideTr = insideTr.insert(insideTr.mapping.map(gOpenPos) + 1, xNode);
  check(guardedApply(state, insideTr).ok, 'moving a leaf into a container is allowed');

  // Moving </g> before <g> keeps the multiset but breaks nesting: refused.
  const closeNode = state.doc.nodeAt(gClosePos)!;
  check(closeNode.type.name === 'tag' && closeNode.attrs.token.raw === '</g>', 'closing node found');
  let badTr = state.tr.delete(gClosePos, gClosePos + 1);
  badTr = badTr.insert(badTr.mapping.map(gOpenPos), closeNode);
  const badRes = guardedApply(state, badTr);
  check(!badRes.ok && badRes.reason === 'nesting', 'crossing drag-drop is rejected');
  check(badRes.state === state, 'rejected transaction leaves state untouched');
}

// ---------------------------------------------------------------------------
// Alt+Arrow and toolbar move commands
// ---------------------------------------------------------------------------
{
  const tokens: Token[] = [
    text('اضغط '),
    X2,
    text(' ثم افتح '),
    G_OPEN,
    text('الإعدادات هنا'),
    G_CLOSE,
    text('.'),
  ];
  const base = EditorState.create({ doc: doc(tokens), plugins: [history()] });
  check(selectedTagPos(base) === null, 'no tag selected initially');
  check(buildTagMoveTransaction(base, 1) === null, 'command is inert without a tag selection');
  check(tagSelectionInfo(base) === null, 'no selection info without a tag selection');

  const selX = selectTag(base, 0); // tags in order: x, g open, g close
  check(selectedTagPos(selX) === 1 + 'اضغط '.length, 'x chip selected');
  const info = tagSelectionInfo(selX);
  check(info !== null && info.index === 1 && info.total === 3, 'selection info index/total');
  eq(info?.token.raw, '<x id="2"/>', 'selection info carries the token');

  // Move later across " ثم": x lands after the first word.
  const tr1 = buildTagMoveTransaction(selX, 1);
  check(tr1 !== null, 'move later produces a transaction');
  const s1 = guardedApply(selX, tr1!).state;
  eq(rawsOf(docToTokens(s1.doc)), ['<x id="2"/>', '<g id="1">', '</g>'], 'x order unchanged');
  eq(
    textOf(docToTokens(s1.doc)),
    'اضغط  ثم افتح الإعدادات هنا.',
    'text characters keep their order on tag move',
  );
  check(selectedTagPos(s1) === 1 + 'اضغط  ثم'.length, 'selection follows the moved tag');
  check(tagSelectionInfo(s1)?.index === 1, 'tag index unchanged');

  // The first text segment is now "اضغط  ثم" before x.
  const beforeX = s1.doc.textBetween(0, selectedTagPos(s1)!, '');
  eq(beforeX, 'اضغط  ثم', 'tag moved after the second word');

  // Move earlier twice: back across " ثم" then across "اضغط".
  const tr2 = buildTagMoveTransaction(s1, -1)!;
  const s2 = guardedApply(s1, tr2).state;
  eq(
    s2.doc.textBetween(0, selectedTagPos(s2)!, ''),
    'اضغط  ',
    'moving earlier goes back one word (adjacent texts merge)',
  );
  const tr3 = buildTagMoveTransaction(s2, -1)!;
  const s3 = guardedApply(s2, tr3).state;
  check(selectedTagPos(s3) === 1, 'x at paragraph start');
  check(buildTagMoveTransaction(s3, -1) === null, 'cannot move earlier past the start');
  eq(
    textOf(docToTokens(s3.doc)),
    'اضغط  ثم افتح الإعدادات هنا.',
    'moving x to the start keeps all text characters',
  );

  // History: undo/redo restores exact tag positions.
  let undoed: EditorState | null = null;
  check(
    undo(s2, (tr) => {
      undoed = s2.apply(tr);
    }),
    'undo runs after tag moves',
  );
  const undoneState = undoed as unknown as EditorState;
  eq(docToTokens(undoneState.doc), docToTokens(s1.doc), 'undo restores previous tag position');
  let redoed: EditorState | null = null;
  redo(undoneState, (tr) => {
    redoed = undoneState.apply(tr);
  });
  eq(
    docToTokens((redoed as unknown as EditorState).doc),
    docToTokens(s2.doc),
    'redo re-applies tag move',
  );
}

{
  // Moving an opening tag later across a multi-word text: crosses one word.
  const tokens: Token[] = [
    text('one two '),
    G_OPEN,
    text('three four five'),
    G_CLOSE,
    text(' end'),
  ];
  let state = selectTag(EditorState.create({ doc: doc(tokens) }), 0);
  const s1 = guardedApply(state, buildTagMoveTransaction(state, 1)!).state;
  const t1 = docToTokens(s1.doc);
  eq(
    t1.map((t) => (t.kind === 'tag' ? t.raw : t.text)),
    ['one two three', '<g id="1">', ' four five', '</g>', ' end'],
    'opening tag moves after the next word and stays nested',
  );
  // Now move the tag later again across "four": crosses one more word.
  const s2 = guardedApply(s1, buildTagMoveTransaction(s1, 1)!).state;
  const t2 = docToTokens(s2.doc);
  eq(
    t2.map((t) => (t.kind === 'tag' ? t.raw : t.text)),
    ['one two three four', '<g id="1">', ' five', '</g>', ' end'],
    'second later move crosses one more word',
  );
  // Select </g> (index 1) and move it earlier across " five": it lands inside
  // its container, still nested.
  state = selectTag(s2, 1);
  const s3 = guardedApply(state, buildTagMoveTransaction(state, -1)!).state;
  check(tagsWellNested(s3.doc), 'moving closing tag before its last word stays nested');
  eq(
    docToTokens(s3.doc).map((t) => (t.kind === 'tag' ? t.raw : t.text)),
    ['one two three four', '<g id="1">', ' ', '</g>', 'five end'],
    'closing tag can move earlier inside its container',
  );
  // One more earlier move crosses the whitespace chunk between the tags and
  // leaves the closing tag immediately after its opening tag (still nested).
  state = selectTag(s3, 1);
  const s4 = guardedApply(state, buildTagMoveTransaction(state, -1)!).state;
  eq(
    docToTokens(s4.doc).map((t) => (t.kind === 'tag' ? t.raw : t.text)),
    ['one two three four', '<g id="1">', '</g>', ' five end'],
    'closing tag crosses a whitespace-only chunk',
  );
  // Moving </g> earlier again would cross <g> itself: the guard reports
  // nesting and the view keeps the previous state.
  state = selectTag(s4, 1);
  const badTr = buildTagMoveTransaction(state, -1)!;
  check(badTr !== null, 'move command still builds the crossing transaction');
  const badCheck = guardedApply(state, badTr);
  check(!badCheck.ok && badCheck.reason === 'nesting', 'crossing keyboard move is reported as nesting');
  check(badCheck.state === state, 'crossing keyboard move is not applied');
}

{
  // Adjacent tags swap, including when text sits between words only in RTL.
  const tokens: Token[] = [X1, X2];
  let state = selectTag(EditorState.create({ doc: doc(tokens) }), 0);
  eq(
    docToTokens(guardedApply(state, buildTagMoveTransaction(state, 1)!).state.doc).map((t) =>
      t.kind === 'tag' ? t.raw : t.text,
    ),
    ['<x id="2"/>', '<x id="1"/>'],
    'adjacent tags swap on move later',
  );
  // A single-word text neighbour swaps with the whole word.
  state = selectTag(EditorState.create({ doc: doc([X1, text('word ')]) }), 0);
  const s = guardedApply(state, buildTagMoveTransaction(state, 1)!).state;
  eq(
    docToTokens(s.doc).map((t) => (t.kind === 'tag' ? t.raw : t.text)),
    ['word', '<x id="1"/>', ' '],
    'tag moves across a single-word chunk',
  );
  // RTL letters and diacritics count as word characters; punctuation is skipped.
  const rtl: Token[] = [text('مرحبا كَلِمَة، '), X1, text(' بَيت ')];
  const rstate = selectTag(EditorState.create({ doc: doc(rtl) }), 0);
  const r1 = guardedApply(rstate, buildTagMoveTransaction(rstate, -1)!).state;
  eq(
    docToTokens(r1.doc)[0],
    { kind: 'text', text: 'مرحبا ' },
    'moving earlier lands before the previous word, after the comma+space',
  );
  eq(
    docToTokens(r1.doc).map((t) => (t.kind === 'tag' ? t.raw : t.text)),
    ['مرحبا ', '<x id="1"/>', 'كَلِمَة،  بَيت '],
    'tag now before the diacritic word',
  );
  eq(
    textOf(docToTokens(r1.doc)),
    'مرحبا كَلِمَة،  بَيت ',
    'RTL move preserves every character',
  );
}

{
  // Vendor paired markers are complete elements, so swapping them is always
  // "nested"; container tags with prefixes must still match.
  const bpt = tag('bpt', '<bpt id="1">[b]</bpt>', 'open', { id: '1' });
  const ept = tag('ept', '<ept id="1">[/b]</ept>', 'close', { id: '1' });
  const state = selectTag(EditorState.create({ doc: doc([text('a '), ept, text(' b '), bpt]) }), 0);
  const res = guardedApply(state, buildTagMoveTransaction(state, 1)!);
  check(res.ok, 'complete vendor elements may be reordered freely');
  eq(
    docToTokens(res.state.doc).map((t) => (t.kind === 'tag' ? t.raw : t.text)),
    ['a  b', '<ept id="1">[/b]</ept>', ' ', '<bpt id="1">[b]</bpt>'],
    'vendor marker order changed, markup byte-exact',
  );
}

console.log(`editor-check: ${passed} checks passed`);

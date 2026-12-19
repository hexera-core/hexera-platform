// Responsibility: Draw the chat's working mark - a small mesh drawing that moves, beside one word, both changing every
// few seconds - for the place where a reply will stand.
// Boundaries: markup and the timer only; the motion lives in css/chat.css and is stilled under reduced motion in
// css/a11y.css. It knows nothing of sessions, messages or runs, and it claims no work.

const O = 'class="tk-o"';
const HEX = [[9, 1.5], [15.5, 5.25], [15.5, 12.75], [9, 16.5], [2.5, 12.75], [2.5, 5.25]];
const pt = ([x, y]) => `${x},${y}`;

/* one 18 px drawing per kind: the frame in stone, the part that moves in the live ink */
export const ICONS = {
  // a cell that splits in four, then one quarter splits again
  grid: `<rect ${O} x="2.5" y="2.5" width="13" height="13"/><path class="tk-d1" d="M9 2.5v13"/><path class="tk-d1" d="M2.5 9h13"/>`
    + `<path class="tk-d2" d="M12.25 2.5v6.5"/><path class="tk-d2" d="M9 5.75h6.5"/>`,
  // a node dropped into a triangle, joined to its corners
  node: `<polygon ${O} points="2.5,15 9,2.5 15.5,15"/><path class="tk-sp" d="M9 10.8V2.5"/><path class="tk-sp tk-sp1" d="M9 10.8L2.5 15"/>`
    + `<path class="tk-sp tk-sp2" d="M9 10.8L15.5 15"/><circle class="tk-n" cx="2.5" cy="15" r="1.2"/><circle class="tk-n" cx="9" cy="2.5" r="1.2"/>`
    + `<circle class="tk-n" cx="15.5" cy="15" r="1.2"/><circle class="tk-n tk-np" cx="9" cy="10.8" r="1.4"/>`,
  // six cells of a hexagon lighting in turn
  hex: HEX.map((p, i) => `<polygon class="tk-c tk-c${i}" points="9,9 ${pt(p)} ${pt(HEX[(i + 1) % 6])}"/>`).join("")
    + `<polygon ${O} points="${HEX.map(pt).join(" ")}"/><path ${O} d="M9 1.5v15M2.5 5.25l13 7.5M15.5 5.25l-13 7.5"/>`,
  // a residual falling on its axes
  plot: `<path ${O} d="M3 2.5v12.5h12.5"/><path class="tk-pl" d="M4.5 4.5c3.5 0 3 8 10.5 8.6"/>`,
};

// Thinking, said in a mesher's vocabulary, each word with the drawing that goes with it. NOT the operations a run
// performs ("refining", "smoothing", "meshing"): those would read as a run under way while only a reply is written.
export const STEPS = [["Thinking", "grid"], ["Triangulating", "node"], ["Tessellating", "hex"], ["Converging", "plot"],
  ["Iterating", "grid"], ["Discretizing", "hex"], ["Interpolating", "node"]];
export const EVERY_MS = 2600;   // one loop of every drawing (css/chat.css): a drawing is swapped as its loop ends

const mark = (kind) => `<svg class="tk-mark" data-k="${kind}" viewBox="0 0 18 18" aria-hidden="true" focusable="false">${ICONS[kind]}</svg>`;

/** The small working mark alone (the hexagon), for a one-line "working" state such as "Reading your part…". */
export function workingMark() { return mark("hex"); }

/* the mark and its first word; a screen reader hears one steady label, not every change */
export function thinkingHtml() {
  const [word, kind] = STEPS[0];
  return `<span class="tk" aria-label="Hexera is working">${mark(kind)}<span class="tk-w" aria-hidden="true">${word}</span></span>`;
}

/* change the drawing and the word for as long as `host` stays in the page; the timer ends itself once it leaves */
export function runThinking(host, every = EVERY_MS) {
  const word = host && host.querySelector ? host.querySelector(".tk-w") : null;
  if (!word) return null;
  let i = 0;
  const timer = setInterval(() => {
    if (!host.isConnected) { clearInterval(timer); return; }
    i = (i + 1) % STEPS.length;
    const [text, kind] = STEPS[i];
    const old = host.querySelector(".tk-mark");
    if (old) old.outerHTML = mark(kind);
    // once the work says what it is doing, its own words stay (sayDoing); only the drawing keeps moving
    if (!host.dataset.doing) word.textContent = text;
  }, every);
  return timer;
}

/* WHAT THE ENGINEER IS DOING NOW (Areen, 15 Dec): the plain words of the tool it is running ("Building mesh 2..."),
   in place of the mesher's word, until its checked reply takes the bubble's place */
export function sayDoing(host, words) {
  const word = host && host.querySelector ? host.querySelector(".tk-w") : null;
  if (!word || !words) return;
  host.dataset.doing = String(words);
  word.textContent = String(words);
  word.classList.add("tk-doing");
}

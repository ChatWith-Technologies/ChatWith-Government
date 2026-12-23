import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const checker = fileURLToPath(new URL("./check-sourcepack.mjs", import.meta.url));
const url = "https://www.congress.gov/";
const claim = `Example: [Congress.gov record](${url})`;
const pack = ["## Question", "Example?", "## Claims", claim, "## Sources",
  url, "## Caveats", "Example only.", "## Not Approved For", "Publication."].join("\n\n");
const packWithSources = (sources) =>
  pack.replace(`## Sources\n\n${url}`, `## Sources\n\n${sources}`);

function check(t, text, error) {
  const dir = mkdtempSync(join(tmpdir(), "sourcepack-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const file = join(dir, "example.md");
  writeFileSync(file, text);
  const result = spawnSync(process.execPath, [checker, file], { encoding: "utf8" });
  assert.equal(result.status, error ? 1 : 0, result.stderr);
  if (error) assert.match(result.stderr, error);
}

for (const fake of [
  "See ## Question", "### Question", "## Questions", "    ## Question",
  "<!-- ## Question -->", "<!--\n## Question\n-->", "```md\n## Question\n```",
  "~~~~\n~~~\n## Question\n~~~~", "> ## Question",
]) {
  test("reject false heading " + JSON.stringify(fake), (t) =>
    check(t, pack.replace("## Question", fake), /missing required heading: ## Question/));
}

for (const fake of ["<!-- " + url + " -->", "~~~\n" + url + "\n~~~",
  "    " + url, "## Other\n" + url, "# Other\n" + url]) {
  test("reject misplaced evidence " + JSON.stringify(fake), (t) =>
    check(t, packWithSources(fake), /sources section has no links/));
}

test("accept CRLF, trailing hashes and a fenced example", (t) =>
  check(t, ("~~~\n## Claims\n~~~\n" + pack.replace("## Claims", "  ## Claims ##")).replaceAll("\n", "\r\n")));
test("hidden heading cannot mask the real claim", (t) =>
  check(t, "<!-- ## Claims -->\n" + pack.replace(claim, "fraud " + url), /blocked high-risk/));
test("reject duplicate sources", (t) =>
  check(t, pack + "\n## Sources\n" + url, /duplicate required heading/));
test("preserve source host checks", (t) =>
  check(t, packWithSources("https://congress.gov.example.org/"), /not allowlisted/));
test("a backtick in the opening label leaves the claim visible", (t) =>
  check(t, pack.replace(claim, "``` a ` b\nfraud " + url), /blocked high-risk/));
test("a tilde in the opening label still starts a code block", (t) =>
  check(t, pack.replace(claim, "~~~ a ~ b\nfraud " + url + "\n~~~\n" + claim)));

test("uncited claim without any link is rejected", (t) =>
  check(t, pack.replace(claim, "An unsupported assertion."), /lacks allowlisted source link/));
test("blocked language is checked without any link", (t) =>
  check(t, pack.replace(claim, "corrupt motive with no link"), /blocked high-risk/));
test("empty claims section is rejected", (t) =>
  check(t, pack.replace(claim, ""), /claims section has no visible content/));

for (const hidden of ["<!-- guidance only, no visible claim -->", "```\nonly code\n```",
  "    indented code only"]) {
  test("hidden-only claims section is rejected " + JSON.stringify(hidden), (t) =>
    check(t, pack.replace(claim, hidden), /claims section has no visible content/));
}

for (const middle of ["```\nignored\n```", "    ignored code"]) {
  test("ignored code between claims keeps them separate " + JSON.stringify(middle), (t) =>
    check(t, pack.replace(claim, claim + "\n" + middle + "\nAn unsupported assertion."),
      /lacks allowlisted source link/));
}

// Inline code is literal visible text, not evidence, and comment markers
// inside it do not hide claims or links.
test("inline code URL cannot cite a claim", (t) =>
  check(t, pack.replace(claim, "Unsupported assertion. `" + url + "`"), /lacks allowlisted source link/));
test("comment opener inside inline code cannot hide an uncited paragraph", (t) =>
  check(t, pack.replace(claim, claim + " `<!--`\n\nUncited assertion. -->"), /lacks allowlisted source link/));
test("multiline code span keeps comment delimiters literal", (t) =>
  check(t, pack.replace(claim, claim + " `<!--\nstill code -->`\n\nUncited assertion."), /lacks allowlisted source link/));
test("comment markers inside inline code do not hide an allowed link", (t) =>
  check(t, pack.replace(claim, "`<!--` " + claim + " -->")));

// Each list item carries its own citation requirement.
test("each list item needs its own allowlisted link", (t) =>
  check(t, pack.replace(claim, "- " + claim + "\n- Uncited assertion."), /lacks allowlisted source link/));
test("the first list item is checked on its own", (t) =>
  check(t, pack.replace(claim, "- Uncited assertion.\n- " + claim), /lacks allowlisted source link/));
test("a fully cited list passes", (t) =>
  check(t, pack.replace(claim, "- " + claim + "\n- " + claim + " more detail")));
test("ordered list items are checked separately", (t) =>
  check(t, pack.replace(claim, "1. " + claim + "\n2. Uncited assertion."), /lacks allowlisted source link/));

// Subheadings and thematic breaks organize the section; they are not claims.
test("a subheading before a cited claim is not a claim", (t) =>
  check(t, pack.replace(claim, "### Background\n\n" + claim)));
test("a subheading without a blank line still leaves the cited claim", (t) =>
  check(t, pack.replace(claim, "### Background\n" + claim)));
test("a thematic break before a cited claim is not a claim", (t) =>
  check(t, pack.replace(claim, "---\n\n" + claim)));

// An unmatched backtick run stays literal
// text: it cannot suppress the HTML comment markers that follow it, or a
// stray backtick would expose the comment's URL as claim evidence.
test("an unmatched backtick cannot expose a comment URL", (t) =>
  check(t, pack.replace(claim, "Unsupported assertion. ` <!-- " + url + " -->"),
    /lacks allowlisted source link/));
test("a stray unmatched backtick does not break a real citation", (t) =>
  check(t, pack.replace(claim, claim + " stray ` backtick")));
// A subheading or thematic break without a blank line still ends the claim
// before it; the following uncited line is its own unit.
test("a subheading flushes the claim before it without a blank line", (t) =>
  check(t, pack.replace(claim, claim + "\n### Background\nUncited assertion."),
    /lacks allowlisted source link/));
test("a thematic break flushes the claim before it without a blank line", (t) =>
  check(t, pack.replace(claim, claim + "\n***\nUncited assertion."),
    /lacks allowlisted source link/));
test("cited claims on both sides of a thematic break pass", (t) =>
  check(t, pack.replace(claim, claim + "\n***\n" + claim + " restated.")));
// Blocked wording is matched across wrapped lines of one paragraph.
test("blocked wording is found across wrapped lines", (t) =>
  check(t, pack.replace(claim, claim + " caused\nby a vote."), /blocked high-risk/));
// An indented line directly after a visible paragraph line is a prose
// continuation: its wording is checked, while it stays out of the evidence
// stream and standalone indented code stays hidden.
test("indented continuation wording is checked after a visible paragraph", (t) =>
  check(t, pack.replace(claim, claim + "\n    fraud"), /blocked high-risk/));
test("standalone indented code stays hidden even with blocked wording", (t) =>
  check(t, pack.replace(claim, claim + "\n\n    fraud")));
test("an indented continuation without blocked wording passes", (t) =>
  check(t, pack.replace(claim, claim + "\n    plain detail")));

// Wrapped paragraphs share one citation, and the joined visible wording is
// still checked. Real comments stay hidden after inline code.
test("wrapped paragraph lines share one citation", (t) =>
  check(t, pack.replace(claim, "Anchoring claim over two\nlines with [Congress.gov](" + url + ").")));
test("continuation wording is checked even with a citation", (t) =>
  check(t, pack.replace(claim, claim + "\ncorrupt scheme detail"), /blocked high-risk/));
test("real comments still hide content after inline code", (t) =>
  check(t, pack.replace(claim, claim + " `x` <!-- hidden note -->\n\nUncited assertion."), /lacks allowlisted source link/));

const repoCheck = [
  "examples/public-records-proof-sample.sourcepack.md",
  "examples/congress-bill-anchor.sourcepack.md",
  "examples/fec-committee-spending-anchor.sourcepack.md",
  "examples/lda-lobbying-anchor.sourcepack.md",
  "examples/usaspending-award-anchor.sourcepack.md",
  "templates/sourcepack.md",
].map((relative) => fileURLToPath(new URL(`../${relative}`, import.meta.url)));

test("examples and template pass the checker", () => {
  const result = spawnSync(process.execPath, [checker, ...repoCheck], { encoding: "utf8" });
  assert.equal(result.status, 0, result.stderr);
});

for (const gap of ["", " "]) {
  test("unmatched tick before multiline comment hides link, gap " + gap.length, (t) =>
    check(t, pack.replace(claim, "Assertion `" + gap + "<!--\n" + url + "\n-->"),
      /lacks allowlisted source link/));
}
test("unmatched tick cannot expose a hidden source", (t) =>
  check(t, packWithSources("`<!--\n" + url + "\n-->"), /sources section has no links/));
test("multiline comment preserves paragraph separator", (t) =>
  check(t, pack.replace(claim, claim + " `<!--\n-->\nUncited."), /lacks allowlisted/));
test("quote needs its own citation", (t) =>
  check(t, pack.replace(claim, claim + "\n> Uncited."), /lacks allowlisted/));
test("wrapped quote can share its own citation", (t) =>
  check(t, pack.replace(claim, "> Wrapped\n> " + claim)));
test("underlined heading cannot cite following prose", (t) =>
  check(t, pack.replace(claim, claim + "\n===\nUncited."), /no visible content/));
test("underlined heading ends the claims section before cited prose", (t) =>
  check(t, pack.replace(claim, "Background\n---\n" + claim), /no visible content/));
for (const marker of ["### Background", "***"]) {
  test("standalone code after " + marker, (t) =>
    check(t, pack.replace(claim, claim + "\n" + marker + "\n    fraud")));
}

test("quoted paragraph can wrap without repeating the marker", (t) =>
  check(t, pack.replace(claim, "> " + claim + "\ncontinued detail")));
test("uncited paragraph after a blank is outside the quote", (t) =>
  check(t, pack.replace(claim, "> " + claim + "\n\nUncited."), /lacks allowlisted/));
test("lazy quote continuation still checks wording", (t) =>
  check(t, pack.replace(claim, "> " + claim + " caused\nby a vote."), /blocked high-risk/));
test("noninitial ordered marker cannot interrupt an inline span", (t) =>
  check(t, packWithSources("`<!--\n2. `\n" + url + "\n-->")));
test("noninitial marker without closing tick keeps comment hidden", (t) =>
  check(t, packWithSources("`<!--\n2. plain\n" + url + "\n-->"), /sources section has no links/));
for (const marker of ["1.", "-"]) {
  test("new list interrupts inline comment and exposes visible source " + marker, (t) =>
    check(t, packWithSources("`<!--\n" + marker + " `\n" + url + "\n-->")));
  test("block comment still hides a list source " + marker, (t) =>
    check(t, packWithSources("<!--\n" + marker + " " + url + "\n-->"), /sources section has no links/));
}
test("quoted list can wrap without a marker", (t) =>
  check(t, pack.replace(claim, "> - " + claim + "\ncontinued detail")));
test("blank ends a quoted list paragraph", (t) =>
  check(t, pack.replace(claim, "> - " + claim + "\n\nUncited."), /lacks allowlisted/));
test("unmarked equals line is quoted continuation text", (t) =>
  check(t, pack.replace(claim, "> " + claim + "\n===\ncontinued detail")));
test("explicit quoted heading cannot cite following prose", (t) =>
  check(t, pack.replace(claim, "> " + claim + "\n> ===\n> Uncited."), /lacks allowlisted/));
test("noninitial marker keeps visible claim link in prose", (t) =>
  check(t, pack.replace(claim, "Claim wording. `<!--\n2. `\n" + url + "\n-->")));
test("noninitial marker cannot expose hidden claim link", (t) =>
  check(t, pack.replace(claim, "Claim wording. `<!--\n2. plain\n" + url + "\n-->"), /lacks allowlisted/));
test("a new list outside a quote cannot borrow its link", (t) =>
  check(t, pack.replace(claim, "> " + claim + "\n2. Uncited."), /lacks allowlisted/));
test("a quoted block comment cannot supply a source", (t) =>
  check(t, packWithSources("> <!--\n> " + url + "\n> -->"), /sources section has no links/));
test("a list item block comment cannot supply a source", (t) =>
  check(t, packWithSources("- <!--\n  - " + url + "\n  -->"), /sources section has no links/));

for (const [name, prefix, next, gap] of [
  ["quote", "> ", "> ", ""],
  ["quoted list", "> - ", ">   ", ""],
  ["quoted lazy underline", "> ", "> ", "===\n"],
  ["listed lazy underline", "- ", "  ", "===\n"],
  ["nested quote", "> > ", "> > ", ""],
  ["continued quote", "> Intro\n", "> ", ""],
  ["continued list", "- Intro\n  ", "  ", "===\n"],
]) {
  const hidden = prefix + "Unsupported assertion. <!--\n" + gap + next + url + "\n" + next + "-->";
  test(name + " cannot use a commented URL as a citation", (t) =>
    check(t, pack.replace(claim, hidden), /lacks allowlisted/));
  test(name + " cannot use a commented URL as a source", (t) =>
    check(t, packWithSources(hidden), /sources section has no links/));
}
test("a separate quote can supply a visible source", (t) =>
  check(t, packWithSources("Text <!--\n> " + url + "\n> -->")));
test("comment closing inside a quote leaves following link visible", (t) =>
  check(t, packWithSources("> Text <!--\n> hidden --> " + url)));

for (const marker of ["2.", "3)"]) {
  const heading = "Text\n" + marker + " visible text <!--\n===\n  ";
  test(marker + " in prose leaves a real heading before a cited claim", (t) =>
    check(t, pack.replace(claim, heading + claim + "\n  -->")));
  test(marker + " in prose leaves a real heading before a visible source", (t) =>
    check(t, packWithSources(heading + url + "\n  -->")));
  test(marker + " after a blank starts a real list", (t) =>
    check(t, packWithSources("Text\n\n" + marker + " text <!--\n===\n  " + url + "\n  -->"),
      /sources section has no links/));
}
test("numbered list interrupt keeps lazy comment hidden", (t) =>
  check(t, packWithSources("Text\n1. text <!--\n===\n  " + url + "\n  -->"), /sources section has no links/));
test("quoted numbered prose keeps lazy comment hidden", (t) =>
  check(t, packWithSources("> Text\n> 2. text <!--\n===\n>   " + url + "\n>   -->"), /sources section has no links/));

for (const [name, text, error] of [
  ["short empty comment", claim + " <!--> fraud", /blocked/],
  ["empty comment", claim + " <!---> fraud", /blocked/],
  ["ordered sibling", "1. " + claim + " <!--\n2. Uncited fraud\n-->", /blocked/],
  ["list underline", "- " + claim + "\n  ===\n  Uncited.", /lacks allowlisted/],
  ["ordered underline", "1. " + claim + " <!--\n   ===\n   fraud\n   -->", /blocked/],
  ["quoted span", "> " + claim + " `<!--\n> ` fraud", /blocked/],
  ["continued wording", claim + "\n    first\n    fraud", /blocked/],
  ["wrapped phrase", claim + " caused\n    by a vote", /blocked/],
  ["raw block", claim + " <!--\n<div>\nfraud\n</div>\n-->", /raw HTML/],
  ["parentheses", "Record (" + url + ")"],
]) test(name, (t) => check(t, pack.replace(claim, text), error));

for (const text of [
  ...["    code", "<!-- note -->", "<!--\nnote\n-->"].map(prefix =>
    prefix + "\n2. text <!--\n===\n  " + url + "\n  -->"),
  "Note <!--\n``` a ` b\n" + url + "\n-->",
  "> Note <!--\n-\n> " + url + "\n> -->",
  "> Note <!--\n--\n> " + url + "\n> -->",
  "> ~~~\n> " + url + "\n> ~~~",
  "- ~~~\n  " + url + "\n  ~~~",
  "## Other <!-- note -->\n" + url, "Other Section\n-------------\n" + url,
  "<script>" + url + "</script>", "<style>" + url + "</style>",
]) test("exclude " + JSON.stringify(text), (t) =>
  check(t, packWithSources(text), /no links|raw HTML/));
for (const text of ["1. Note <!--\n2. " + url + "\n-->", "- Note <!--\n  ===\n  " + url + "\n  -->"])
  test("visible " + JSON.stringify(text), (t) => check(t, packWithSources(text)));
for (const text of [" (https://example.org/)", "\n    https://example.org/"])
  test("check source " + JSON.stringify(text), (t) =>
    check(t, packWithSources(url + text), /not allowlisted/));
test("a quote fence cannot hide an outside claim", (t) =>
  check(t, pack.replace(claim, claim + "\n\n> ~~~\n> sample\n\nfraud " + url), /blocked/));
test("multiline raw tags cannot supply a citation", (t) =>
  check(t, packWithSources("<script\n src='" + url + "'>"), /raw HTML/));
test("a comment containing an HTML sample stays hidden", (t) =>
  check(t, packWithSources("<!-- <div> -->\n" + url)));

for (const [opening, continuation] of [
  ["- > ", "  > "], ["- - ", "    "], ["> - ", ">   "], ["1. > - ", "   >   "],
]) {
  for (const marker of ["~~~", "\x60\x60\x60", "Note <!--"]) {
    const end = marker === "Note <!--" ? "-->" : marker;
    const example = opening + marker + "\n" + continuation + url + "\n" + continuation + end;
    test("hidden nested example " + opening + marker, (t) =>
      check(t, packWithSources(example), /no links/));
  }
}
for (const prefix of ["> ", "- ", "- > ", "10. "]) {
  test("standalone code in " + prefix, (t) =>
    check(t, packWithSources(prefix + "    " + url), /no links/));
}
test("quoted paragraph may wrap onto an indented line", (t) =>
  check(t, pack.replace(claim, "> See\n>     " + url)));
for (const after of [".", ",", ";", ":"]) {
  test("bare URL before " + after, (t) =>
    check(t, pack.replace(claim, "See https://www.congress.gov" + after)));
}
test("angle link", (t) => check(t, packWithSources("<https://www.congress.gov>.")));
test("punctuation cannot hide another host", (t) =>
  check(t, packWithSources(url + " <https://congress.gov.invalid>."), /not allowlisted/));
for (const tag of ["<!DOCTYPE html>", "<?target x?>", "<![CDATA[" + url + "]]>"])
  test("reject " + tag, (t) => check(t, packWithSources(tag + "\n" + url), /raw HTML/));
for (const tag of ["<div>", "<script>"]) {
  test("ignore commented " + tag, (t) =>
    check(t, packWithSources("Text <!--\n" + tag + " -->\n" + url)));
  test("ignore code sample " + tag, (t) =>
    check(t, pack.replace(claim, claim + " \x60" + tag + "\ncode\x60")));
}
test("a different section cannot supply claims", (t) =>
  check(t, pack.replace(claim, "Outside Section\n-------------\n" + claim), /no visible content/));
test("ignore other section after a cited claim", (t) =>
  check(t, pack.replace(claim, claim + "\nOutside Section\n-------------\nUncited outside text.")));
test("wide list heading cannot cite later prose", (t) =>
  check(t, pack.replace(claim, "10. " + claim + "\n    ===\n    Uncited."), /lacks allowlisted/));

for (const [prefix, padding] of [["- ", 4], ["1. ", 4], ["10. ", 4], ["123. ", 5], ["> 10. ", 4]]) {
  const continuation = (prefix.startsWith(">") ? "> " : "") + " ".repeat(padding);
  for (const child of ["- ", "1. "]) {
    test("nested item must cite its own record " + prefix + child, (t) =>
      check(t, pack.replace(claim, prefix + claim + "\n" + continuation + child + "Uncited."), /lacks allowlisted/));
    test("nested item can cite its own record " + prefix + child, (t) =>
      check(t, pack.replace(claim, prefix + claim + "\n" + continuation + child + claim)));
  }
  test("indented prose under " + prefix, (t) =>
    check(t, pack.replace(claim, prefix + claim + "\n" + continuation + "2. visible continuation")));
}
test("continued numbering in a bullet", (t) =>
  check(t, pack.replace(claim, "- " + claim + "\n  2. visible continuation")));
test("ordered sibling must have its own link", (t) =>
  check(t, pack.replace(claim, "1. " + claim + "\n2. Uncited."), /lacks allowlisted/));
test("deep child cannot reuse earlier links", (t) =>
  check(t, pack.replace(claim, "10. " + claim + "\n    - " + claim + "\n      - Uncited."), /lacks allowlisted/));
for (const marker of ["- ", "> "]) {
  test("tab before visible source " + marker, (t) => check(t, packWithSources(marker + "\t" + url)));
  test("second tab begins code " + marker, (t) => check(t, packWithSources(marker + "\t\t" + url), /no links/));
}

for (const [name, start, prefix] of [
  ["wide", "10. " + claim, "    "],
  ["nested", "10. " + claim + "\n    - " + claim, "      "],
  ["quoted", "> 10. " + claim, ">     "],
]) {
  for (const separator of ["### Background", "***", "_ _ _"]) {
    const body = start + "\n" + prefix + separator + "\n" + prefix;
    test(name + " " + separator + " ends the preceding claim", (t) =>
      check(t, pack.replace(claim, body + "Uncited adjacent prose."), /lacks allowlisted/));
    test(name + " " + separator + " permits a separately cited claim", (t) =>
      check(t, pack.replace(claim, body + claim)));
  }
}
test("a second heading inside the same item cannot donate its link", (t) =>
  check(t, pack.replace(claim, "10. " + claim + "\n    ***\n    ### " + claim + "\n    Uncited."), /lacks allowlisted/));
test("a later divider in the same item also ends a cited paragraph", (t) =>
  check(t, pack.replace(claim, "10. " + claim + "\n    ***\n    " + claim + "\n    ***\n    Uncited."), /lacks allowlisted/));

for (const [name, parent, padding, quote] of [
  ["bullet", "- ", "    ", ""],
  ["ordered", "1. ", "    ", ""],
  ["wide", "10. ", "    ", ""],
  ["quoted", "10. ", "    ", "> "],
  ["deep", "- " + claim + "\n\n  - ", "    ", ""],
]) {
  const start = quote + parent + claim + "\n" + quote.trim() + "\n" + quote + padding;
  for (const marker of ["- ", "1. "]) {
    test(name + " loose list checks child " + marker, (t) =>
      check(t, pack.replace(claim, start + marker + "Uncited."), /lacks allowlisted/));
    test(name + " loose list permits cited child " + marker, (t) =>
      check(t, pack.replace(claim, start + marker + claim)));
  }
  test(name + " loose list checks wording", (t) =>
    check(t, pack.replace(claim, start + "- fraud " + url), /blocked high-risk/));
  test(name + " loose list ignores real code", (t) =>
    check(t, pack.replace(claim, start + "    - fraud")));
}
test("loose list paragraph cannot borrow an earlier citation", (t) =>
  check(t, pack.replace(claim, "10. " + claim + "\n\n    Uncited."), /lacks allowlisted/));
test("a second nested item after a blank needs its own link", (t) =>
  check(t, pack.replace(claim, "10. " + claim + "\n\n    - " + claim + "\n    - Uncited."), /lacks allowlisted/));
test("a loose list code sample cannot donate a source", (t) =>
  check(t, packWithSources("10. Example\n\n    ~~~\n    " + url + "\n    ~~~"), /no links/));
test("a loose list can contain a visible source", (t) =>
  check(t, packWithSources("10. Example\n\n    " + url)));

for (const [opening, prefix] of [
  ["10. > ", "    > "], ["> 10. - ", ">       "], ["10. > - ", "    >   "],
]) {
  for (const boundary of ["### Background", "  ### Details", "***", "_ _ _", "- - -"]) {
    const body = opening + claim + "\n" + prefix + boundary + "\n" + prefix;
    test("combined markers separate " + opening + boundary, (t) =>
      check(t, pack.replace(claim, body + "Uncited."), /lacks allowlisted/));
    test("combined markers accept " + opening + boundary, (t) =>
      check(t, pack.replace(claim, body + claim)));
  }
}

for (const [opening, continuation] of [
  ["10.  ", "        "], ["-   ", "       "], ["> 10.    ", ">           "],
  ["10.  -   ", "            "], ["10.  > ", "     >    "], ["-\t", "       "],
]) {
  for (const boundary of ["### Background", "***", "_ _ _", "---"]) {
    const body = opening + claim + "\n" + continuation + boundary + "\n" + continuation;
    test("list padding separates " + opening + boundary, (t) =>
      check(t, pack.replace(claim, body + "Uncited adjacent prose."), /lacks allowlisted/));
    test("list padding permits " + opening + boundary, (t) =>
      check(t, pack.replace(claim, body + claim)));
  }
}
test("list padding beyond four spaces starts code", (t) =>
  check(t, packWithSources("10.     " + url), /no links/));
test("list padding of four spaces allows prose", (t) =>
  check(t, packWithSources("10.    " + url)));

for (const separator of ["### Background", "***", "_ _ _", "---"]) {
  const prefix = "10.  > -   " + claim + "\n         >   " + separator + "\n         >   ";
  test("padded nested quote separates " + separator, (t) =>
    check(t, pack.replace(claim, prefix + "Uncited adjacent prose."), /lacks allowlisted/));
  test("padded nested quote accepts cited prose after " + separator, (t) =>
    check(t, pack.replace(claim, prefix + claim)));
}
test("padded nested quote keeps ordinary wrapped prose", (t) =>
  check(t, pack.replace(claim, "10.  > -   " + claim + "\n         >   wrapped wording")));
test("padded nested quote keeps actual code out of evidence", (t) =>
  check(t, packWithSources("10.  > -   Example\n\n         >   " + url), /no links/));

for (const [opening, prefix] of [
  ["10. > ", "    > "], ["10.  > ", "     > "], ["- > ", "  > "],
  ["> 10. > ", ">     > "], ["10. > > ", "    > > "],
]) {
  const first = opening + claim + "\n" + prefix.trimEnd() + "\n" + prefix;
  test("quoted blank prevents code citation " + opening, (t) =>
    check(t, pack.replace(claim, first + "    Hidden " + url + "\n" + prefix + "Uncited."), /lacks allowlisted/));
  test("quoted blank excludes code wording " + opening, (t) =>
    check(t, pack.replace(claim, first + "    fraud\n" + prefix + claim)));
  test("quoted blank prevents code sources " + opening, (t) =>
    check(t, packWithSources(opening + "Note\n" + prefix.trimEnd() + "\n" + prefix + "    " + url), /no links/));
  test("quoted blank retains visible wording " + opening, (t) =>
    check(t, pack.replace(claim, first + "   fraud " + url), /blocked high-risk/));
  test("quoted blank is necessary to start indented code " + opening, (t) =>
    check(t, pack.replace(claim, opening + "See\n" + prefix + "    " + url)));
}

for (const quote of ["         >   ", "          >   "]) {
  const start = "10.  > -   " + claim + "\n" + quote + "### Background\n" + quote;
  for (const marker of ["", "### More", "***", "_ _ _", "---"]) {
    const gap = "\n" + (quote + marker).trimEnd() + "\n" + quote;
    test("repeated quote separates " + quote.length + " " + marker, (t) =>
      check(t, pack.replace(claim, start + claim + gap + "Uncited."), /lacks allowlisted/));
    test("repeated quote permits cited prose " + quote.length + " " + marker, (t) =>
      check(t, pack.replace(claim, start + claim + gap + claim)));
  }
  test("repeated quote prevents backward citation " + quote.length, (t) =>
    check(t, pack.replace(claim, start + "Uncited.\n" + quote.trimEnd() + "\n" + quote + claim), /lacks allowlisted/));
}

for (const [opening, prefix] of [
  ["10. > ", "    > "], ["10.  > ", "     > "], ["> 10. > ", ">     > "],
  ["10. > > ", "    > > "], ["10. > ", "\t> "], ["- > ", "  > "],
]) {
  const label = JSON.stringify([opening, prefix]);
  const hidden = [prefix + "<!--", prefix.trimEnd(), prefix + url, prefix + "-->"].join("\n");
  test("quoted comment cannot cite prose " + label, (t) =>
    check(t, pack.replace(claim, opening + claim + "\n" + hidden + "\n" + prefix + "Uncited."),
      /claim paragraph lacks allowlisted source link: [ >]*Uncited/));
  test("quoted comment cannot supply a source " + label, (t) =>
    check(t, packWithSources(opening + "Note\n" + hidden), /sources section has no links/));
  test("quoted comment permits visible citation " + label, (t) =>
    check(t, pack.replace(claim, opening + claim + "\n" + hidden + "\n" + prefix + claim)));
}

for (const prefix of ["         >   ", "          >   "]) {
  const body = (first) => "10.  > -   " + first + "\n" + prefix + "### Background\n" +
    prefix.trimEnd() + "\n" + prefix;
  test("padded code cannot cite " + prefix.length, (t) =>
    check(t, pack.replace(claim, body(claim) + "    " + url + "\n" + prefix + "Uncited."), /lacks allowlisted/));
  test("padded code cannot supply sources " + prefix.length, (t) =>
    check(t, packWithSources(body("Note") + "    " + url), /no links/));
  test("padded code excludes wording " + prefix.length, (t) =>
    check(t, pack.replace(claim, body(claim) + "    fraud\n" + prefix + claim)));
  test("padded visible wording remains " + prefix.length, (t) =>
    check(t, pack.replace(claim, body(claim) + "fraud " + url), /blocked high-risk/));
}

for (const opening of ["10. > ", "- > ", "> ", "10. ", "> - "]) {
  const start = opening + claim + "\n" + opening.replace(/^(10\.|-)/, (s) => " ".repeat(s.length)).replace("> - ", ">   ") + "<!--\n";
  test("comment ends with container " + opening, (t) =>
    check(t, pack.replace(claim, start + "### Background\nfraud\n-->"), /blocked high-risk/));
  test("comment ends before outside link " + opening, (t) =>
    check(t, packWithSources(start.replace(claim, "Note") + url)));
}

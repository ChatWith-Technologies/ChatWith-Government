#!/usr/bin/env node

import { readFileSync } from "node:fs";

const files = process.argv.slice(2);
const allowlistedHosts = [
  "congress.gov",
  "clerk.house.gov",
  "senate.gov",
  "disclosures-clerk.house.gov",
  "efdsearch.senate.gov",
  "fec.gov",
  "lda.senate.gov",
  "efile.fara.gov",
  "sec.gov",
  "sam.gov",
  "usaspending.gov",
  "federalregister.gov",
];

const requiredHeadings = [
  "## Question",
  "## Claims",
  "## Sources",
  "## Caveats",
  "## Not Approved For",
];

const forbiddenClaimPattern =
  /\b(bribery|bribe|corrupt|fraud|illegal|criminal|caused by|because of donations|motive|intent|profit from stock)\b/i;

const atxHeadingLine = /^ {0,3}#{1,6}(?:[ \t]|$)/;
const thematicBreakLine = /^ {0,3}(?:(?:\*[ \t]*){3,}|(?:_[ \t]*){3,}|(?:-[ \t]*){3,})$/;
const setextLine = /^ {0,3}(?:=+|-+)[ \t]*$/;
const quotePrefix = /^ {0,3}>[ \t]?/;
// Tabs are expanded before parsing. One to four spaces before content
// set the list indentation. With five or more, only one belongs to the
// marker and the remaining spaces can introduce an indented code block.
const listMarkerLine = /^ {0,3}(?:[-*+]|\d{1,9}[.)])(?: {1,4}(?=\S)| |$)/;

// Only a nonempty bullet or an ordered list starting at one may
// interrupt a paragraph. Other numbers can still start later list items.
const listInterrupt = /^ {0,3}(?:[-*+]|0{0,8}1[.)])[ \t]+\S/;

// Inline code spans are opened and closed by backtick runs of equal length.
// Returns the [start, end) ranges of matched spans; a run that never meets a
// matching closer stays literal text. Masking replaces span text with spaces
// so positions and surrounding text are preserved.
function maskCodeSpans(text) {
  const runs = [];
  for (let i = 0; i < text.length;) {
    if (text[i] === "`") {
      let end = i;
      while (end < text.length && text[end] === "`") end += 1;
      runs.push([i, end]);
      i = end;
    } else {
      i += 1;
    }
  }
  const hidden = [];
  let openTicks = 0;
  let openStart = -1;
  for (const [start, end] of runs) {
    if (openTicks === 0) {
      openTicks = end - start;
      openStart = start;
    } else if (end - start === openTicks) {
      hidden.push([openStart, end]);
      openTicks = 0;
      openStart = -1;
    }
  }
  const chars = text.split("");
  for (const [start, end] of hidden) chars.fill(" ", start, end);
  return chars.join("");
}

// Strip real HTML comments while keeping inline code spans literal: a
// `<!--` or `-->` inside a code span is visible text, not a comment
// boundary. Comment state persists across lines, and so does an unclosed
// code run, because a code span may continue on the next line. Inside an
// open comment every backtick is comment content; the comment ends only at
// `-->`. A backtick run only opens code state when an equal-length run can
// close it: within the same paragraph. Never let a stray opener hide a
// comment delimiter just because a different section has a backtick.
function fenceMarker(line) {
  return /^ {0,3}(`{3,}(?![^`]*`)|~{3,})/.exec(line)?.[1];
}

// A fence can sit inside any sequence of quotes and list items. Keep
// each prefix in order so closing lines must match the same containers.
function containers(text) {
  const path = [];
  let depth = 0;
  while (true) {
    const quote = text.match(quotePrefix);
    const prefix = quote ?? text.match(listMarkerLine);
    if (!prefix) break;
    if (quote) depth++;
    path.push(quote ? ">" : prefix[0].length);
    text = text.slice(prefix[0].length);
  }
  return { text, path, depth };
}

// Blank lines end paragraphs, but a list continues when the next
// content is still indented to its content column. A quote must repeat
// its marker even on blank lines to retain the nested list.
function continueContainers(line, path) {
  let matched = 0;
  for (const step of path) {
    if (step === ">") {
      // Readers differ on extra padding before a repeated nested quote.
      // Use the same path for citations, comments and code. An omitted
      // quote marker still ends the quote, including on a blank line.
      if (matched > 0 && /^ {4,}>/.test(line)) {
        line = line.trimStart();
      }
      if (!quotePrefix.test(line)) break;
      line = line.replace(quotePrefix, "");
    } else {
      if (line.trim() && line.search(/\S/) < step) break;
      line = line.slice(step);
    }
    matched++;
  }
  return { rest: line, matched };
}

function paragraphContext(line, previous) {
  let depth = 0;
  while (quotePrefix.test(line)) {
    depth++;
    line = line.replace(quotePrefix, "");
  }
  // A marker such as "2." can start a list after a blank or heading,
  // but cannot interrupt ordinary prose in the same container.
  const listed = listMarkerLine.test(line) &&
    (!previous.prose || depth !== previous.depth || previous.listed || listInterrupt.test(line));
  if (listed) depth += containers(line).depth;
  const width = listed ? line.match(listMarkerLine)[0].length : previous.width;
  const lazy = /^(?: {0,3}=+| {0,3}-{1,2})[ \t]*$/.test(line) &&
    (depth < previous.depth || (previous.listed && line.search(/\S/) < width));
  const boundary = depth > previous.depth || (listed && !lazy) || !line.trim() ||
    atxHeadingLine.test(line) || thematicBreakLine.test(line) ||
    (!lazy && setextLine.test(line)) || !!fenceMarker(line);
  return {
    boundary, width,
    depth: boundary ? depth : previous.depth,
    listed: listed || (!boundary && previous.listed),
    prose: !!line.trim() && !atxHeadingLine.test(line) &&
      !thematicBreakLine.test(line) && (lazy || !setextLine.test(line)),
  };
}

function hasCloser(lines, index, from, length, context) {
  for (let n = index; n < lines.length; n++) {
    const line = lines[n];
    if (n !== index) {
      context = paragraphContext(line, context);
      if (context.boundary) break;
    }
    for (const run of line.slice(n === index ? from : 0).matchAll(/`+/g)) {
      if (run[0].length === length) return true;
    }
  }
  return false;
}

function stripComments(lines, index, state) {
  const line = lines[index];
  let { comment, ticks } = state;
  let visible = "";
  let prose = "";
  function append(text) {
    visible += text;
    prose += text;
  }
  let i = 0;
  while (i < line.length) {
    if (comment) {
      const close = line.indexOf("-->", i);
      if (close < 0) break;
      comment = false;
      i = close + 3;
      continue;
    }
    if (ticks > 0) {
      const tick = line.indexOf("`", i);
      if (tick < 0) {
        visible += line.slice(i);
        break;
      }
      visible += line.slice(i, tick);
      let end = tick;
      while (end < line.length && line[end] === "`") end += 1;
      // The closing run stays visible text; only the comment search skips it.
      visible += line.slice(tick, end);
      if (end - tick === ticks) ticks = 0;
      i = end;
      continue;
    }
    const commentAt = line.indexOf("<!--", i);
    const tickAt = line.indexOf("`", i);
    if (tickAt >= 0 && (commentAt < 0 || tickAt < commentAt)) {
      append(line.slice(i, tickAt));
      let end = tickAt;
      while (end < line.length && line[end] === "`") end += 1;
      visible += line.slice(tickAt, end);
      const runLength = end - tickAt;
      if (hasCloser(lines, index, end, runLength, state.context)) ticks = runLength;
      i = end;
      continue;
    }
    if (commentAt < 0) {
      append(line.slice(i));
      break;
    }
    append(line.slice(i, commentAt));
    const empty = /^<!---?>/.exec(line.slice(commentAt));
    if (empty) {
      i = commentAt + empty[0].length;
      continue;
    }
    // A block comment can contain whole lists. An inline comment
    // cannot extend into a different paragraph.
    // Use the parsed content column. A continued list can indent
    // a quote beyond the three spaces allowed at the top level.
    const prefix = line.slice(state.contentStart, commentAt);
    comment = prefix.trim() ? "inline" : "block";
    i = commentAt + 4;
  }
  return { visible, prose, comment, ticks };
}

function expandTabs(line) {
  // Markdown tabs advance to the next four-column stop, including
  // columns already consumed by a quote or list marker.
  if (!line.includes("\t")) return line;
  return line.split("\t").map((part, index, parts) =>
    index === parts.length - 1 ? part : part + " ".repeat(4 - part.length % 4)
  ).join("");
}

// Read the template's top-level sections once so headings and evidence use
// the same boundaries. Code examples and HTML comments are not evidence.
function readSections(markdown, report) {
  const sections = new Map();
  let body;
  let bodyKey;
  let fence;
  let fencePath;
  let active = [];
  let comment = false;
  let codeTicks = 0;
  const emptyContext = { depth: 0, listed: false, prose: false };
  let context = emptyContext;
  const lines = markdown.split(/\r\n?|\n/).map(expandTabs);
  for (const [index, line] of lines.entries()) {
    if (fence) {
      const { rest, matched } = continueContainers(line, fencePath);
      const inner = matched === fencePath.length ? rest : null;
      if (inner === null || fence.test(inner)) {
        fence = undefined;
        context = emptyContext;
        codeTicks = 0;
      }
      if (inner !== null) {
        if (body) body.push("");
        continue;
      }
    }
    const { rest, matched } = continueContainers(line, active);
    // A block comment cannot hide text outside its opening containers.
    if (comment === "block" && matched < active.length) {
      comment = false;
      context = emptyContext;
      codeTicks = 0;
      if (body) body.push("");
    }
    const added = containers(rest);
    const path = [...active.slice(0, matched), ...added.path];
    const content = added.text;
    const depth = path.filter((step) => step === ">").length;
    // A line containing only the active container markers ends prose
    // even when a list indents the quote beyond the top-level limit.
    // Keep the path for the next line so its code indentation is relative.
    if (comment !== "block" && !content.trim() && added.path.every((step) => step === ">")) {
      active = path;
      context = emptyContext;
      comment = false;
      codeTicks = 0;
      if (body) body.push("");
      continue;
    }
    const inlineBefore = comment === "inline";
    const previous = context;
    context = paragraphContext(line, previous);
    if (comment === "inline" && context.boundary) comment = false;
    if (!comment) {
      // Only actual item markers open a list. Numbered text inside an
      // existing paragraph can be a continuation.
      active = previous.prose && !context.boundary && !listInterrupt.test(rest)
        ? active.slice(0, matched) : path;
      const marker = fenceMarker(content);
      if (marker) {
        if (body) body.push("");
        fencePath = path;
        fence = new RegExp("^ {0,3}" + marker[0] + "{" + marker.length + ",}[ \\t]*$");
        codeTicks = 0;
        continue;
      }
      // Indentation cannot begin a code block midway through prose.
      if (/^(?: {4}| {0,3}\t)/.test(content) &&
          (!previous.prose || depth > previous.depth || context.listed && context.boundary)) {
        if (body) body.push("");
        context = emptyContext;
        codeTicks = 0;
        continue;
      }
    }

    const stripped = stripComments(lines, index, {
      comment, ticks: codeTicks, context, contentStart: line.length - content.length,
    });
    if (stripped.comment === "block" && !comment) active = path;
    comment = stripped.comment;
    codeTicks = stripped.ticks;
    const visible = stripped.visible;
    // A blank line ends the paragraph, so an unclosed code run cannot keep
    // hiding comment markers on later lines.
    if (!visible.trim() && !codeTicks && comment !== "inline") context = emptyContext;
    // Inspect only text outside code spans and comments. A raw block
    // opener at the start of a line cannot hide in an unclosed comment.
    const rawHtml = /<(?:\/?[a-z][\w-]*(?=\s|\/?>|$)|![a-z]|!\[CDATA\[|\?)/i;
    if (rawHtml.test(stripped.prose) ||
        (inlineBefore && comment === "inline" && /^ {0,3}</.test(content) && rawHtml.test(content))) {
      report("unsupported raw HTML");
    }

    const heading = /^ {0,3}(#{1,2})(?:[ \t]+(.*))?$/.exec(visible);
    if (heading && !comment) {
      body = undefined;
      if (heading[1] === "##") {
        const key = "## " + (heading[2] ?? "").replace(/[ \t]+#+[ \t]*$/, "").trim();
        if (requiredHeadings.includes(key)) {
          if (sections.has(key)) report("duplicate required heading: " + key);
          body = [];
          sections.set(key, body);
          bodyKey = key;
        }
      }
    } else if (body) {
      // A top-level underlined heading starts a different section.
      if (previous.prose && !previous.depth &&
          !previous.listed && setextLine.test(visible) && !inlineBefore) {
        body.pop();
        body = undefined;
      } else {
        // Keep consecutive indented wording together. When normal text
        // resumes it must supply its own evidence after the indented run.
        if (bodyKey === "## Claims" && /^(?: {4}| {0,3}\t)/.test(body.at(-1) ?? "") &&
            !/^(?: {4}| {0,3}\t)/.test(visible)) body.push("");
        body.push(visible);
      }
    }
  }
  return sections;
}

function markdownLinks(text) {
  // Links inside inline code are not Markdown links or bare sources; code is
  // visible wording, not evidence.
  return [...maskCodeSpans(text).matchAll(/\[[^\]]+\]\((https?:\/\/[^)\s]+)\)|https?:\/\/[^\s)<>]+/g)]
    .map((match) => match[1] ?? match[0].replace(/[.,;:!?]+$/, ""));
}

function hostAllowed(url) {
  try {
    const host = new URL(url).hostname.toLowerCase();
    return allowlistedHosts.some((allowed) => host === allowed || host.endsWith(`.${allowed}`));
  } catch {
    return false;
  }
}

function fail(failures, file, message) {
  failures.push(`${file}: ${message}`);
}

if (files.length === 0) {
  process.stderr.write("check-sourcepack: provide at least one markdown file\n");
  process.exit(2);
}

const failures = [];

for (const file of files) {
  const markdown = readFileSync(file, "utf-8");

  const sections = readSections(markdown, (message) =>
    fail(failures, file, message),
  );
  for (const heading of requiredHeadings) {
    if (!sections.has(heading)) {
      fail(failures, file, `missing required heading: ${heading}`);
    }
  }

  const claims = sections.get("## Claims")?.join("\n") ?? "";
  const sources = sections.get("## Sources")?.join("\n") ?? "";
  const sourceLinks = markdownLinks(sources);

  if (sourceLinks.length === 0) {
    fail(failures, file, "sources section has no links");
  }

  for (const url of sourceLinks) {
    if (!hostAllowed(url)) {
      fail(failures, file, `source URL is not allowlisted: ${url}`);
    }
  }

  // Every visible claim paragraph needs an allowlisted primary link, and
  // blocked wording is checked even when the paragraph carries no URL. An
  // empty or hidden-only Claims section is not a usable pack. Subheadings
  // and thematic breaks organize the section and are not claims; they also
  // end the claim before them when no blank line separates them. Each list
  // item is checked on its own; lines wrapped inside one paragraph may
  // share its citation, but the joined visible wording is still checked.
  const claimUnits = [];
  let paragraph = [];
  let path = [];
  const flush = () => {
    if (paragraph.length) claimUnits.push(paragraph.join("\n"));
    paragraph = [];
  };
  for (const line of claims.split("\n")) {
    const { rest, matched } = continueContainers(line, path);
    const parents = path.slice(0, matched);
    if (!rest.trim()) {
      flush();
      path = parents;
      continue;
    }
    // Only a fully matched container can turn its preceding paragraph
    // into a heading. An omitted quote marker can continue ordinary prose.
    const continuing = matched === path.length && paragraph.length > 0;
    if (continuing && setextLine.test(rest)) {
      paragraph = [];
      continue;
    }
    if (atxHeadingLine.test(rest) || thematicBreakLine.test(rest)) {
      flush();
      path = parents;
      continue;
    }
    // Siblings may start at any number. Only a bullet or an ordered
    // start at one can interrupt a paragraph in the same container.
    const marker = continuing ? listInterrupt : listMarkerLine;
    if (quotePrefix.test(rest) || marker.test(rest)) {
      flush();
      const opened = containers(rest);
      path = [...parents, ...opened.path];
      if (!opened.text.trim() || atxHeadingLine.test(opened.text) ||
          thematicBreakLine.test(opened.text)) continue;
      paragraph.push(opened.text);
    } else {
      // Preserve the path on a lazy continuation without explicit markers.
      if (!paragraph.length) path = parents;
      paragraph.push(rest);
    }
  }
  flush();
  if (sections.has("## Claims") && claimUnits.length === 0) {
    fail(failures, file, "claims section has no visible content");
  }
  for (const unit of claimUnits) {
    const links = markdownLinks(unit);
    if (links.length === 0 || !links.some(hostAllowed)) {
      fail(failures, file, `claim paragraph lacks allowlisted source link: ${unit.slice(0, 80)}`);
    }
    // Whitespace is normalized so a blocked phrase wrapped across lines is
    // still found.
    if (forbiddenClaimPattern.test(unit.replace(/\s+/g, " "))) {
      fail(failures, file, `claim paragraph contains blocked high-risk language: ${unit.slice(0, 80)}`);
    }
  }
}

if (failures.length > 0) {
  process.stderr.write(`check-sourcepack: ${failures.length} failure(s)\n`);
  for (const failure of failures) {
    process.stderr.write(`- ${failure}\n`);
  }
  process.exit(1);
}

process.stdout.write(`check-sourcepack: ${files.length} file(s) passed\n`);

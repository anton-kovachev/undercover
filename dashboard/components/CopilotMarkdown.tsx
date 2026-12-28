"use client";

import type { ReactElement, ReactNode } from "react";
import Link from "next/link";

const CLAIM_TOKEN = /CLM-[A-Za-z0-9][A-Za-z0-9-]*/y;

function safeHref(value: string): string | null {
  const href = value.trim();
  if (/^https?:\/\//i.test(href) || /^mailto:/i.test(href)) {
    return href;
  }
  if (
    href.startsWith("/") &&
    !href.startsWith("//") &&
    !href.startsWith("/\\")
  ) {
    return href;
  }
  return null;
}

function wrapInline(kind: string, value: string, key: string): ReactElement {
  if (kind === "code") {
    return <code key={key}>{value}</code>;
  }
  if (kind === "bold") {
    return <strong key={key}>{inline(value, key)}</strong>;
  }
  if (kind === "italic") {
    return <em key={key}>{inline(value, key)}</em>;
  }
  if (kind === "strike") {
    return <del key={key}>{inline(value, key)}</del>;
  }
  if (kind === "claim") {
    return (
      <Link href={`/claims/${encodeURIComponent(value)}`} key={key}>
        {value}
      </Link>
    );
  }
  if (kind === "link") {
    const delimiter = value.indexOf("](");
    const label = value.slice(1, delimiter);
    const href = safeHref(value.slice(delimiter + 2, -1));
    if (href) {
      const external = /^https?:\/\//i.test(href);
      return (
        <a
          href={href}
          key={key}
          rel={external ? "noopener noreferrer" : undefined}
          target={external ? "_blank" : undefined}
        >
          {label}
        </a>
      );
    }
    return <span key={key}>{label}</span>;
  }
  return <span key={key}>{value}</span>;
}

interface InlineToken {
  end: number;
  node: ReactNode;
}

function delimitedToken(
  text: string,
  position: number,
  delimiter: string,
  kind: string,
  key: string,
): InlineToken | null {
  if (!text.startsWith(delimiter, position)) {
    return null;
  }
  const close = text.indexOf(delimiter, position + delimiter.length);
  if (close <= position + delimiter.length) {
    return null;
  }
  const value = text.slice(position + delimiter.length, close);
  return {
    end: close + delimiter.length,
    node: wrapInline(kind, value, key),
  };
}

function tokenAt(
  text: string,
  position: number,
  key: string,
): InlineToken | null {
  const code = delimitedToken(text, position, "`", "code", key);
  if (code) {
    return code;
  }
  if (text[position] === "[") {
    const labelEnd = text.indexOf("](", position + 1);
    const linkEnd = labelEnd < 0 ? -1 : text.indexOf(")", labelEnd + 2);
    if (labelEnd > position + 1 && linkEnd > labelEnd + 2) {
      const value = text.slice(position, linkEnd + 1);
      return {
        end: linkEnd + 1,
        node: wrapInline("link", value, key),
      };
    }
  }
  const bold = delimitedToken(text, position, "**", "bold", key);
  if (bold) {
    return bold;
  }
  const strike = delimitedToken(text, position, "~~", "strike", key);
  if (strike) {
    return strike;
  }
  const italic = delimitedToken(text, position, "*", "italic", key);
  if (italic) {
    return italic;
  }
  CLAIM_TOKEN.lastIndex = position;
  const claim = CLAIM_TOKEN.exec(text);
  if (claim) {
    return {
      end: CLAIM_TOKEN.lastIndex,
      node: wrapInline("claim", claim[0], key),
    };
  }
  return null;
}

function inline(text: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let position = 0;
  let plainStart = 0;
  let tokenNumber = 0;

  while (position < text.length) {
    const key = `${keyPrefix}-${String(tokenNumber)}`;
    const token = tokenAt(text, position, key);
    if (!token) {
      position += 1;
      continue;
    }
    if (plainStart < position) {
      nodes.push(text.slice(plainStart, position));
    }
    nodes.push(token.node);
    position = token.end;
    plainStart = position;
    tokenNumber += 1;
  }
  if (plainStart < text.length) {
    nodes.push(text.slice(plainStart));
  }
  return nodes;
}

function isTableDivider(line: string): boolean {
  const columns = line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|");
  return (
    columns.length > 0 && columns.every((cell) => /^:?-+:?$/.test(cell.trim()))
  );
}

function tableCells(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((cell) => cell.trim());
}

interface ParsedBlock {
  node: ReactNode;
  next: number;
}

function parseCode(lines: string[], index: number, key: string): ParsedBlock {
  const code: string[] = [];
  let next = index + 1;
  while (next < lines.length && !lines[next]?.trim().startsWith("```")) {
    code.push(lines[next] ?? "");
    next += 1;
  }
  if (next < lines.length) {
    next += 1;
  }
  return {
    node: (
      <pre key={key}>
        <code>{code.join("\n")}</code>
      </pre>
    ),
    next,
  };
}

function parseTable(lines: string[], index: number, key: string): ParsedBlock {
  const headers = tableCells(lines[index] ?? "");
  const rows: string[][] = [];
  let next = index + 2;
  while (next < lines.length && (lines[next] ?? "").includes("|")) {
    rows.push(tableCells(lines[next] ?? ""));
    next += 1;
  }
  return {
    node: (
      <div
        className="copilot-markdown-table"
        key={key}
        role="region"
        aria-label="Answer table"
      >
        <table>
          <thead>
            <tr>
              {headers.map((header, cellIndex) => (
                <th key={`${key}-h-${String(cellIndex)}`}>
                  {inline(header, `${key}-h-${String(cellIndex)}`)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, rowIndex) => (
              <tr key={`${key}-r-${String(rowIndex)}`}>
                {headers.map((_, cellIndex) => (
                  <td
                    key={`${key}-r-${String(rowIndex)}-c-${String(cellIndex)}`}
                  >
                    {inline(
                      row[cellIndex] ?? "",
                      `${key}-r-${String(rowIndex)}-c-${String(cellIndex)}`,
                    )}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    ),
    next,
  };
}

function parseList(
  lines: string[],
  index: number,
  key: string,
  ordered: boolean,
): ParsedBlock {
  const matches = ordered
    ? (line: string) => /^\s*\d+[.)]\s+/.test(line)
    : (line: string) => /^\s*[-*+]\s+/.test(line);
  const strip = ordered
    ? (line: string) => line.replace(/^\s*\d+[.)]\s+/, "")
    : (line: string) => line.replace(/^\s*[-*+]\s+/, "");
  const items: string[] = [];
  let next = index;
  while (next < lines.length && matches(lines[next] ?? "")) {
    items.push(strip(lines[next] ?? ""));
    next += 1;
  }
  const List = ordered ? "ol" : "ul";
  return {
    node: (
      <List key={key}>
        {items.map((item, itemIndex) => (
          <li key={`${key}-${String(itemIndex)}`}>
            {inline(item, `${key}-${String(itemIndex)}`)}
          </li>
        ))}
      </List>
    ),
    next,
  };
}

function parseQuote(lines: string[], index: number, key: string): ParsedBlock {
  const quote: string[] = [];
  let next = index;
  while (next < lines.length && /^>\s?/.test(lines[next] ?? "")) {
    quote.push((lines[next] ?? "").replace(/^>\s?/, ""));
    next += 1;
  }
  return {
    node: (
      <blockquote key={key}>
        <p>{inline(quote.join(" "), key)}</p>
      </blockquote>
    ),
    next,
  };
}

function parseParagraph(
  lines: string[],
  index: number,
  key: string,
): ParsedBlock {
  const content: string[] = [];
  let next = index;
  while (next < lines.length && (lines[next] ?? "").trim()) {
    const line = lines[next] ?? "";
    const nextLine = lines[next + 1] ?? "";
    const beginsBlock =
      line.trimStart().startsWith("```") ||
      /^#{1,6}\s/.test(line) ||
      /^\s*[-*+]\s+/.test(line) ||
      /^\s*\d+[.)]\s+/.test(line) ||
      line.startsWith(">") ||
      (line.includes("|") && isTableDivider(nextLine));
    if (beginsBlock) {
      break;
    }
    content.push(line);
    next += 1;
  }
  return {
    node: <p key={key}>{inline(content.join(" "), key)}</p>,
    next,
  };
}

function parseBlock(lines: string[], index: number, key: string): ParsedBlock {
  const line = lines[index] ?? "";
  if (line.trim().startsWith("```")) {
    return parseCode(lines, index, key);
  }
  if (line.includes("|") && isTableDivider(lines[index + 1] ?? "")) {
    return parseTable(lines, index, key);
  }
  const heading = /^#{1,6}\s/.exec(line);
  if (heading) {
    const level = Math.min(heading[0].trimEnd().length, 4);
    const Tag = `h${String(level)}` as "h1" | "h2" | "h3" | "h4";
    return {
      node: <Tag key={key}>{inline(line.slice(heading[0].length), key)}</Tag>,
      next: index + 1,
    };
  }
  if (/^\s*[-*+]\s+/.test(line)) {
    return parseList(lines, index, key, false);
  }
  if (/^\s*\d+[.)]\s+/.test(line)) {
    return parseList(lines, index, key, true);
  }
  if (/^>\s?/.test(line)) {
    return parseQuote(lines, index, key);
  }
  return parseParagraph(lines, index, key);
}

export function CopilotMarkdown({ content }: Readonly<{ content: string }>) {
  const lines = content.replace(/\r\n?/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let index = 0;
  let blockKey = 0;
  while (index < lines.length) {
    if (!(lines[index] ?? "").trim()) {
      index += 1;
      continue;
    }
    const parsed = parseBlock(lines, index, `block-${String(blockKey)}`);
    blocks.push(parsed.node);
    index = parsed.next > index ? parsed.next : index + 1;
    blockKey += 1;
  }
  return <div className="copilot-markdown">{blocks}</div>;
}

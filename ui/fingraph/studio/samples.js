/* Starter questions for a new chat.
 *
 * The pool mixes three kinds so a new chat is not four variations of one
 * company: figure questions about companies already in the graph (answered
 * from their filings), profile questions about any listed company (answered
 * from SEC and the web; a financial follow-up then builds that company's
 * graph), and general finance concepts. Each pick is drawn from a different
 * company/topic and the order changes every time.
 */

const OUTSIDE = ["Nvidia", "Amazon", "Alphabet", "Meta", "Rivian", "Snowflake", "Netflix", "Walmart"];

const CONCEPTS = [
  "What is free cash flow?",
  "What is EBITDA?",
  "How is operating margin calculated?",
  "What is the difference between a 10-K and a 10-Q?",
];

function shortCompany(name) {
  return String(name || "").replace(/\b(CORPORATION|INC|INCORPORATED|CORP|LTD|LLC|PLC)\b\.?/gi, "")
    .replace(/[,\s]+$/, "").trim() || String(name || "");
}

/** Title-case an all-caps SEC name ("MICROSOFT CORP" -> "Microsoft"). */
function display(name) {
  const short = shortCompany(name);
  return short === short.toUpperCase() && short.length > 4
    ? short.charAt(0) + short.slice(1).toLowerCase()
    : short;
}

function covered(company) {
  const name = display(company.name);
  const fy = company.latest && company.latest.fiscal_year;
  const year = fy ? `fiscal ${fy}` : "the latest period";
  return [
    { topic: name, text: `What was ${name}'s total net sales in ${year}?` },
    { topic: name, text: `What did ${name} report for gross profit, operating income and R&D in ${year}?` },
    { topic: name, text: `How does ${name}'s revenue break down across its segments?` },
    { topic: name, text: `What are ${name}'s total assets and total liabilities in ${year}?` },
    { topic: name, text: `What does ${name} do?` },
  ];
}

function outside(name) {
  return [
    { topic: name, text: `Tell me about ${name}` },
    { topic: name, text: `What does ${name} do?` },
    { topic: name, text: `Is ${name} listed, and on which exchange?` },
  ];
}

function shuffle(items, random) {
  const out = items.slice();
  for (let i = out.length - 1; i > 0; i--) {
    const j = Math.floor(random() * (i + 1));
    [out[i], out[j]] = [out[j], out[i]];
  }
  return out;
}

/** `count` starter questions, one per company/topic, in a fresh order each call. */
export function pickSampleQuestions(companies, random = Math.random, count = 4) {
  const have = new Set((companies || []).map((c) => display(c.name).toLowerCase()));
  const groups = [];
  for (const company of companies || []) groups.push(shuffle(covered(company), random));
  for (const name of OUTSIDE) {
    if (!have.has(name.toLowerCase())) groups.push(shuffle(outside(name), random));
  }
  groups.push(...CONCEPTS.map((text) => [{ topic: text, text }]));

  const picks = [];
  const used = new Set();
  for (const group of shuffle(groups, random)) {
    const choice = group[0];
    if (used.has(choice.topic)) continue;
    used.add(choice.topic);
    picks.push(choice.text);
    if (picks.length === count) break;
  }
  return picks;
}

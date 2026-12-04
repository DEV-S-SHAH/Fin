// GENERATED from ui/src/studio/samples.ts - edit the .ts, then run `npm run build` in ui/.
const OUTSIDE = ["Nvidia", "Amazon", "Alphabet", "Meta", "Rivian", "Snowflake", "Netflix", "Walmart"];
const CONCEPTS = [
  "What is free cash flow?",
  "What is EBITDA?",
  "How is operating margin calculated?",
  "What is the difference between a 10-K and a 10-Q?"
];
function shortCompany(name) {
  return String(name || "").replace(/\b(CORPORATION|INC|INCORPORATED|CORP|LTD|LLC|PLC)\b\.?/gi, "").replace(/[,\s]+$/, "").trim() || String(name || "");
}
function display(name) {
  const short = shortCompany(name);
  return short === short.toUpperCase() && short.length > 4 ? short.charAt(0) + short.slice(1).toLowerCase() : short;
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
    { topic: name, text: `What does ${name} do?` }
  ];
}
function outside(name) {
  return [
    { topic: name, text: `Tell me about ${name}` },
    { topic: name, text: `What does ${name} do?` },
    { topic: name, text: `Is ${name} listed, and on which exchange?` }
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
function pickSampleQuestions(companies, random = Math.random, count = 4) {
  const have = new Set((companies || []).map((c) => display(c.name).toLowerCase()));
  const groups = [];
  for (const company of companies || []) groups.push(shuffle(covered(company), random));
  for (const name of OUTSIDE) {
    if (!have.has(name.toLowerCase())) groups.push(shuffle(outside(name), random));
  }
  groups.push(...CONCEPTS.map((text) => [{ topic: text, text }]));
  const picks = [];
  const used = /* @__PURE__ */ new Set();
  for (const group of shuffle(groups, random)) {
    const choice = group[0];
    if (used.has(choice.topic)) continue;
    used.add(choice.topic);
    picks.push(choice.text);
    if (picks.length === count) break;
  }
  return picks;
}
export {
  pickSampleQuestions
};

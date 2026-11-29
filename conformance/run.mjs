/**
 * Conformance self-test for algovoi-keystone (Node).
 *
 * Same checks as run.py against the same examples. A PASS here plus a PASS there,
 * with identical computed references, is the Python == Node parity proof.
 *
 *   node conformance/run.mjs
 */
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { verifyChain } from "../node/keystone.mjs";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const EX = join(ROOT, "examples");
const load = (f) => JSON.parse(readFileSync(join(EX, f), "utf-8"));

const PUBLISHED = {
  passport_ref: "sha256:b3594e33998af01bd1ad208172c5c1ac586daa8c75781379f034d97e50b1a9be",
  mandate_ref: "sha256:a4f8cb5ee09b29478ac1cc2f468d66e16d3d25f7a229a31d22ad521e11d04d35",
  policy_bound_ref: "sha256:aaee2091799f376ee8cac802ea4920feaa4eca52950488a3e047ff82e6959a21",
  decision_ref: "sha256:2a444c629892f44fde1bd004aba9be01dd6cc7fe251eecdd545b82dca9f0bf97",
  execution_ref: "sha256:f6e2bfc15b085ed51c4c972de81d1c6b00f4e55b272e2aa12e56bb7c521fc65a",
  trust_query_ref: "sha256:18fb601a08c71eb6bed11e1c117f33bdc0ada6d635ea9bb9cca15e8410ce7ebd",
};

const fails = [];
const g = verifyChain(load("keystone-golden.json"));
if (!g.ok) fails.push("golden not valid");
if (!g.capped || g.cap !== "trust_query_ref") fails.push("golden cap not detected");
const by = Object.fromEntries(g.links.map((l) => [l.name, l.computed]));
for (const [name, ref] of Object.entries(PUBLISHED)) if (by[name] !== ref) fails.push(`golden ${name} != published`);

const b = verifyChain(load("broken-execution.json"));
if (b.ok) fails.push("broken chain reported valid");
if (!b.firstBroken || b.firstBroken.name !== "execution_ref") fails.push("broken: first failure should be execution_ref");
if (b.links.find((l) => l.name === "trust_query_ref").ok) fails.push("broken: cap should also fail");

// cross-party delegation: golden valid; each negative caught by the right assertion
const cp = verifyChain(load("delegation-golden.json"));
if (!cp.ok || !cp.capped) fails.push("cross-party golden not valid/capped");
if (JSON.stringify(cp.assertions.map((a) => a.kind)) !== JSON.stringify(["field_equals", "field_equals", "scope_subset", "scope_subset", "time_within"]))
  fails.push("cross-party golden assertions wrong shape");
for (const [fname, want] of [["delegation-broken-scope", "scope_subset"], ["delegation-broken-delegate", "field_equals"], ["delegation-broken-expired", "time_within"]]) {
  const r = verifyChain(load(`${fname}.json`));
  if (r.ok) fails.push(`${fname} reported valid`);
  else if (!r.failedAssertion || r.failedAssertion.kind !== want) fails.push(`${fname}: expected ${want}, got ${r.failedAssertion ? r.failedAssertion.kind : null}`);
}

// alias escape: '@@name' is the literal '@name' and never resolves, even when a link of
// that name exists; an unescaped unknown alias still fails closed. Same vectors as Python.
const ae = load("alias-escape.json");
for (const c of ae.cases) {
  const exp = c.expect;
  let r = null;
  try { r = verifyChain({ chain: c.chain }); }
  catch (e) {
    if (!exp.error_contains || !e.message.includes(exp.error_contains)) fails.push(`alias ${c.name}: wrong error ${e.message}`);
    continue;
  }
  if (exp.error_contains) { fails.push(`alias ${c.name}: expected an error, chain verified`); continue; }
  if (r.ok !== exp.ok) fails.push(`alias ${c.name}: ok=${r.ok} want ${exp.ok}`);
  for (const l of r.links) {
    if (l.computed !== exp.refs[l.name]) fails.push(`alias ${c.name}/${l.name}: ${l.computed} != ${exp.refs[l.name]}`);
    if (JSON.stringify(l.binds) !== JSON.stringify(exp.binds[l.name])) fails.push(`alias ${c.name}/${l.name}: binds ${JSON.stringify(l.binds)} != ${JSON.stringify(exp.binds[l.name])}`);
  }
}

// assertion paths: an absent field is an error, never undefined -- otherwise field_equals
// between two missing fields compares equal and PASSES. Same vectors as Python.
const ap = load("assertion-paths.json");
for (const c of ap.cases) {
  const exp = c.expect;
  let r = null;
  try { r = verifyChain({ chain: ap.chain, assertions: c.assertions }); }
  catch (e) {
    if (!exp.error_contains || !e.message.includes(exp.error_contains)) fails.push(`apath ${c.name}: wrong error ${e.message}`);
    continue;
  }
  if (exp.error_contains) { fails.push(`apath ${c.name}: expected an error, chain verified`); continue; }
  if (r.ok !== exp.ok) fails.push(`apath ${c.name}: ok=${r.ok} want ${exp.ok}`);
  if (JSON.stringify(r.assertions.map((a) => a.ok)) !== JSON.stringify(exp.assertions_ok))
    fails.push(`apath ${c.name}: assertions ${JSON.stringify(r.assertions.map((a) => a.ok))} != ${JSON.stringify(exp.assertions_ok)}`);
}

const n = g.links.length;
if (fails.length) { console.error("conformance FAIL:", fails.join("; ")); process.exit(1); }
console.log(`algovoi-keystone conformance: PASS (golden ${n}/${n} == published keystone_v1; tampered execution caught; cross-party A->B composes + scope-consistent + in-window, widened/wrong-delegate/expired each rejected by the right check; alias escape ${ae.cases.length} cases, literal '@@' never binds; assertion paths ${ap.cases.length} cases, absent field errors) [Node == Python]`);

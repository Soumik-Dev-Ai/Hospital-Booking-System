// Exercise the same TypeScript helpers used by all three portals, on Node 20+.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const ts = require("../patient/node_modules/typescript");
const code = fs.readFileSync(path.join(__dirname, "../clinic.ts"), "utf8");
const js = ts.transpileModule(code, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;
const clinic = {};
new Function("exports", js)(clinic);

test("a clinic date can differ from the device and UTC dates", () => {
  const instant = "2030-01-01T19:00:00Z";
  assert.deepEqual(clinic.clinicParts(instant, "Asia/Kolkata"), { date: "2030-01-02", time: "00:30" });
  assert.deepEqual(clinic.clinicParts(instant, "America/New_York"), { date: "2030-01-01", time: "14:00" });
  assert.deepEqual(clinic.clinicParts("2030-01-01T19:00:00", "Asia/Kolkata"), { date: "2030-01-02", time: "00:30" });
  assert.throws(() => clinic.clinicParts("", "UTC"));
});

test("all 237 matching visits are reachable including the last page", async () => {
  const rows = Array.from({length: 237}, (_, id) => ({id}));
  const calls = [];
  const get = async (path) => {
    const params = new URL(path, "https://example.test").searchParams;
    const page = Number(params.get("page"));
    assert.equal(params.get("status"), "WARNED");
    assert.equal(params.get("page_size"), "100");
    calls.push(page);
    return {items: rows.slice(100 * (page - 1), 100 * page), total: rows.length};
  };
  assert.deepEqual(await clinic.worklist(get, "/appointments?status=WARNED"), rows);
  assert.deepEqual(calls, [1,2,3]);
});

test("a repeated page cannot silently truncate or loop forever", async () => {
  await assert.rejects(clinic.worklist(async () => ({items: [{id: 1}], total: 5}), "/appointments"), /Refresh/);
});

test("staff reads stay bounded at 10,000 rows with links and explicit pages", async () => {
  for (const portal of ["admin","doctor"]) {
    const calls = [];
    async function apiFetch(path) {
      calls.push(path);
      if (path.includes("/public/clinic")) return {today:"2031-01-31",timezone:"UTC"};
      if (path.includes("/doctor/me")) return {full_name:"Synthetic"};
      if (path.includes("/worklist?") || path.includes("/appointments?")) {
        const page = new URL(path, "http://localhost").searchParams;
        assert.equal(page.get("page"), "2");
        if (portal === "doctor") {
          assert.equal(page.get("from"), "2031-01-31");
          assert.equal(page.get("to"), "2031-02-06");
          assert.equal(page.get("page_size"), "50");
        }
        return {total:10000,items:[],appointments:[],records:[],patients:[],today:"2031-01-31",timezone:"UTC"};
      }
      return [];
    }
    const app = {};
    const src = fs.readFileSync(path.join(__dirname,"..",portal,"src/lib/backend.ts"),"utf8");
    const js = ts.transpileModule(src,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
    new Function("exports","require",js)(app,id=>id.includes("clinic")?clinic:{apiFetch,setClinicDay(){}});
    const query = {scope:"week",day:"",page:2,service:"",view:"visits"};
    const data = portal==="admin" ? await app.loadAdminData("",undefined,query) : await app.fetchDoctorBundle(undefined,query);
    assert.equal(data.total,10000);
    assert.ok(calls.length<=3,calls);
  }
});

test("Retry-After is respected for GET only, with cancellation", async () => {
  const original=global.fetch;
  try {
    let calls=0;
    global.fetch=async()=>({status:++calls===1 ? 429 : 200,headers:new Headers({"Retry-After":"0.01"})});
    assert.equal((await clinic.readWithBackoff("/local",{})).status,200);
    assert.equal(calls,2);
    calls=0;
    assert.equal((await clinic.readWithBackoff("/local",{method:"POST"})).status,429);
    assert.equal(calls,1);
    calls=0;
    const c=new AbortController();
    const get=clinic.readWithBackoff("/local",{signal:c.signal});
    c.abort();
    await assert.rejects(get);
    assert.equal(calls,1);
  } finally {
    global.fetch=original;
  }
});

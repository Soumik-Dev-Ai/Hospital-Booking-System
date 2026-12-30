"use strict";
const $ = id => document.getElementById(id);
const tabs = new BroadcastChannel("north-training");
let generation = 0, busy = false, timer, rolloutVersion;
const names = {
  book:"Book visit", move:"Move visit", waitlist:"Waitlist", check_in:"Check in", no_show:"Record no-show",
  cancel:"Cancel request", escalate:"Urgent handoff", acknowledge:"Confirm live handoff",
  verify:"Verify identity", flag_identity:"Flag identity", interpreter_ready:"Interpreter confirmed",
  withdraw:"Withdraw consent", consent_verified:"Confirm renewed consent", finish:"Record completion",
  review:"Review access", followed_up:"Confirm follow-up", care:"Clinical handoff",
  identity:"Resolve identity", consent:"Review consent", urgent:"Urgent handoff",
  interpreter:"Arrange interpreter", follow_up:"Follow up", review_access:"Review emergency access"
};
function el(tag, text="", style="") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = style;
  return node;
}
function field(form, name, title, choices) {
  const label = el("label", title);
  const input = el(choices ? "select" : "input");
  input.name = name;
  if (choices) {
    for (const [value, text] of choices) input.append(new Option(text,value));
  } else input.type = "checkbox";
  label.append(input);
  form.append(label);
  return input;
}
function button(parent, label, action, style="") {
  const node = el("button",label,style);
  if (action) {
    node.type = "button";
    node.onclick = () => run(action);
  }
  parent.append(node);
}
function message(text) {
  $("notice").hidden = !text;
  $("notice").textContent = text;
}
function reset() {
  generation++;
  rolloutVersion = undefined;
  clearTimeout(timer);
  $("desk").hidden = true;
  $("login").hidden = false;
  $("verify").hidden = true;
  $("verify").reset();
  for (const id of ["rollout","tools","cases","log","counts","who"]) $(id).replaceChildren();
}
async function api(path, data) {
  const res = await fetch("/api/"+path, {
    method:data ? "POST":"GET", headers:{"X-Desk":"1","Content-Type":"application/json",
      ...(rolloutVersion ? {"X-Rollout-Version":String(rolloutVersion)} : {})},
    body:data && JSON.stringify(data), cache:"no-store", signal:AbortSignal.timeout(10000)
  });
  const result = await res.json();
  if (res.status === 401) reset();
  if (!res.ok) throw new Error(result.detail || "Request unsuccessful");
  return result;
}
async function run(action) {
  if (busy) return;
  busy = true;
  message("");
  try { await action(); }
  catch (error) { message(error.message + " Refresh to check the latest state."); }
  finally { busy = false; }
}
async function refresh() {
  const version = generation;
  const q = await api("desk");
  const audit = q.alias === "audit" ? await api("audit") : [];
  if (version !== generation) return;
  $("desk").hidden = false;
  $("login").hidden = true;
  $("who").textContent = q.role+" · "+q.alias+" · "+q.zone;
  clearTimeout(timer);
  timer = setTimeout(() => { reset(); message("Workstation locked. Sign in again."); },
    Math.max(0,Date.parse(q.expires)-Date.now()));
  render(q,audit);
}
async function change(path,data) {
  try { await api(path,data); }
  catch (error) {
    if (rolloutVersion) await refresh();
    throw error;
  }
  await refresh();
}
function form(parent, submit) {
  const node = el("form");
  node.onsubmit = e => { e.preventDefault(); run(() => submit(Object.fromEntries(new FormData(node)))); };
  parent.append(node);
  return node;
}
function patientFields(node, includeUnknown) {
  const patients = [["P100","P100 · Adult"],["P200","P200 · Minor"],["P300","P300 · Adult"]];
  if (includeUnknown) patients.push(["DUP","Duplicate match"],["UNKNOWN","Unmatched"]);
  const subject = field(node,"patient","MPI match",[["","Choose identity"],...patients]);
  subject.required = true;
  field(node,"proxy","Representative",[["","Patient"],["G200","Guardian G200"],["C100","Caregiver C100"],["OTHER","Unverified"]]);
}
const gates = {
  booking: ["audit", "Booking integrity"], worklists: ["schedule", "Worklists"],
  performance: ["lead", "Responsiveness"], continuity: ["lead", "Continuity"],
  clinical: ["doctor", "Clinical operations"]
};
const faults = {
  missing: "Missing booking", duplicate: "Duplicate booking", wrong_patient: "Wrong patient",
  incorrect_cancellation: "Incorrect cancellation", delivery_lost: "Missing delivery receipt",
  wrong_slot: "Slot mismatch"
};
function rolloutPanel(q, date) {
  const host = $("rollout");
  host.replaceChildren();
  const r = q.rollout;
  rolloutVersion = r?.version;
  if (!r) return;
  const panel = el("section", "", "panel rollout " + r.mode);
  host.append(panel);
  const status = el("div", "", "row");
  status.append(el("h2", {shadow:"Shadow schedule", stopped:"Scheduling stopped",
    fallback:"Fallback register", closed:"Cycle closed"}[r.mode]), el("span", "Cycle " + r.cycle, "tag"));
  panel.append(status, el("p", "North outpatient review · Local simulation only. Hospital connections, independent booking and expansion are locked.", "meta"));
  const info = el("div", "", "summary");
  info.append(el("strong",r.staffed ? "Fallback · schedule until " + date(r.staff_until) : "Fallback coverage unconfirmed"),
              el("span",r.compared+" changes compared"),el("span",r.pending+" pending cancellations"));
  panel.append(info);
  if (r.reason) {
    const reason = el("p", "Stop reason · " + (faults[r.reason] || r.reason.replaceAll("_"," ")), "late");
    reason.setAttribute("role","alert");
    panel.append(reason);
  }
  const controls=el("div","","actions");
  const perform = (action,data={}) => change("rollout",{action,...data});
  const add = (label,action,style="ghost",data={}) => button(controls,label,()=>perform(action,data),style);
  const who=q.alias;
  if (r.mode==="shadow") {
    panel.append(el("p", r.staffed ?
      "Compare every change with the simulated previous schedule. Use Stop exercise if there is a concern." :
      "Sign in as scheduling to confirm staffed fallback before booking. Requests can still be queued."));
    if (who==="schedule" && !r.staffed) add("Confirm fallback coverage","staff","");
    if (who==="lead" && r.staffed) {
      const node=form(panel,v=>perform("drill",v));
      field(node,"fault","Rehearsal discrepancy",Object.entries(faults));
      button(node,"Simulate discrepancy",null,"ghost");
      add("Close operating cycle","close");
    }
  } else if (r.mode==="stopped") {
    panel.append(el("p","Stop all schedule changes. Contact the scheduling operator to take over the previous process. Keep urgent handoffs active."));
    if (who==="schedule") add("Take over previous schedule","takeover","");
  } else if (r.mode==="fallback") {
    panel.append(el("p",r.reviewed ? "Auditor confirmed reconciliation. Operations can restart in shadow mode." :
      "Use the previous schedule. Record a cancellation below, then apply it once. An auditor must review all changes before operations can resume."));
    if (r.previous) {
      panel.append(el("h3","Previous schedule"));
      const list=el("ul","","tasks");
      if (!r.previous.length) panel.append(el("p","No active visits in the previous schedule.","meta"));
      for (const prior of r.previous) {
        const row=el("li");
        const current=q.cases.find(c=>c.id===prior.case);
        row.append(el("strong",date(prior.start)),el("span","Case "+prior.case.slice(0,8)),
                   el("span",prior.pending?"Cancellation pending":prior.state.replaceAll("_"," ")));
        if (!current || Date.parse(current.start)!==Date.parse(prior.start) || current.state!==prior.state)
          row.append(el("strong","Shadow mismatch · review required","late"));
        if (prior.state==="booked" && current?.state==="booked" && !current.tasks.urgent) {
          const label=prior.pending?"Apply registered cancellation":"Record fallback cancellation";
          button(row,label,()=>{
            if (confirm(label+" for case "+prior.case.slice(0,8)+"?"))
              return perform(prior.pending?"reconcile":"register_cancel",{case:prior.case});
          },prior.pending?"":"ghost");
        }
        list.append(row);
      }
      panel.append(list);
    }
    if (who==="audit" && !r.pending && !r.reviewed) add("Verify reconciliation","review","");
    if (who==="lead" && r.reviewed) add("Resume shadow mode","resume","");
  } else {
    panel.append(el("p",r.review_ready ? "Simulation complete. Evidence is ready for hospital review." :
      "Review all five gates with the designated training roles. These exercises cannot authorize deployment."));
    const list=el("ul","","tasks");
    for (const [gate,[owner,label]] of Object.entries(gates)) {
      const item=el("li");
      item.append(el("strong",label),el("span",r.gates[gate] ? "Rehearsed by "+owner : "Pending · "+owner));
      if (owner===who && !r.gates[gate]) button(item,"Record "+label.toLowerCase()+" review",()=>perform("attest",{gate}),"ghost");
      list.append(item);
    }
    panel.append(list);
  }
  if (who!=="cover" && r.mode!=="stopped") add("Stop exercise","stop","danger");
  panel.append(controls);
}
function render(q,audit) {
  const date = value => new Date(value).toLocaleString("en-GB", {timeZone:q.zone,
    day:"numeric",month:"short",hour:"2-digit",minute:"2-digit"});
  rolloutPanel(q,date);
  const shadow = !q.rollout || q.rollout.mode==="shadow";
  const scheduling = shadow && (!q.rollout || q.rollout.staffed);
  const role = q.alias;
  const panel = el("div","","panel");
  $("tools").replaceChildren();
  if (role === "desk" && shadow) {
    panel.append(el("h2","New request"));
    const node = form(panel, v => change("cases",{...v,proxy:v.proxy||null,interpreter:!!v.interpreter,
                                               consent:!!v.consent,urgent:!!v.urgent}));
    patientFields(node,true);
    field(node,"channel","Channel",[["phone","Phone"],["desk","Front desk"],["walk_in","Walk-in"]]);
    field(node,"consent","Consent verified");
    field(node,"interpreter","Interpreter needed");
    field(node,"urgent","Urgent");
    button(node,"Create request");
  } else if (role === "schedule" && scheduling) {
    panel.append(el("h2","Provider leave"));
    const node = form(panel, v => change("leave",v));
    const days = Array.from({length:5},(_,i) => new Date(Date.parse(q.today)+i*86400000).toISOString().slice(0,10));
    const open = days.filter(d=>!q.leave.includes(d));
    if (open.length) {
      field(node,"day","Clinic day",open.map(d=>[d,d]));
      button(node,"Block day and flag visits",null,"ghost");
    }
    if (q.leave.length) panel.append(el("p","Blocked days · "+q.leave.join(", "),"meta"));
  } else if (role === "lead") {
    const node = form(panel,v => {
      if (confirm("Disable this training account for the rest of this run?")) return change("staff/"+v.alias+"/disable",{});
    });
    field(node,"alias","Staff account",["desk","schedule","nurse","doctor","audit","cover"].map(a=>[a,a]));
    button(node,"Disable account",null,"danger");
  } else if (role === "cover") {
    const node = form(panel,v=>change("cases/"+encodeURIComponent(v.id)+"/action",{action:"emergency",reason:"urgent_cover"}));
    const input = field(node,"id","Case ID from live urgent handoff");
    input.type = "text"; input.required = true; input.maxLength = 36; input.autocomplete="off";
    button(node,"Request audited 5-minute view");
  }
  if (panel.childElementCount) $("tools").append(panel);
  const overdue = t => Date.parse(t.due) <= Date.now();
  const tasks = q.cases.flatMap(c=>Object.values(c.tasks));
  $("counts").textContent = (q.rollout?.mode==="fallback"?"Shadow queue · ":"")+q.cases.length+" cases · "+tasks.length+" open tasks · "+tasks.filter(overdue).length+" due now";
  $("cases").replaceChildren();
  if (!q.cases.length) $("cases").append(el("p","No cases in your current scope.","meta"));
  const priority = c => c.tasks.urgent ? 0 : Math.min(...Object.values(c.tasks).map(t=>Date.parse(t.due)));
  for (const c of q.cases.sort((a,b)=>priority(a)-priority(b))) {
    const article = el("article");
    const heading = el("div","","row");
    heading.append(el("h2",c.patient || "Case "+c.id.slice(0,8)),el("span",c.state.replaceAll("_"," "),"state"),
                   el("strong",c.start ? date(c.start):""));
    article.append(heading,el("p",c.channel.replaceAll("_"," ")+" · "+c.id,"meta"));
    const list = el("ul","","tasks");
    for (const [key,t] of Object.entries(c.tasks)) {
      const li = el("li","",overdue(t)?"late":"");
      li.append(el("strong",names[key]||key),el("span","Owner · "+t.owner),
                el("time",(overdue(t)?"Due now · ":"Due · ")+date(t.due)));
      list.append(li);
    }
    const actions = el("div","","actions");
    article.append(list,actions);
    const apply = (action,extra={})=>change("cases/"+c.id+"/action",{action,...extra});
    const add = (a,style="ghost") => button(actions,names[a],()=>{
      if (["cancel","no_show","withdraw","finish","review","acknowledge","followed_up","consent_verified"].includes(a)
          && !confirm(names[a]+" for this case?")) return;
      return apply(a);
    },style);
    const t = c.tasks, active = ["waiting","booked","waitlist","checked_in"].includes(c.state);
    if (active && !t.urgent && !["audit","cover"].includes(role)) add("escalate","danger");
    if (active && ["desk","lead","nurse"].includes(role) && !t.consent) add("withdraw");
    if (active && ["desk","schedule","nurse"].includes(role) && !t.identity) add("flag_identity");
    if (role === "desk" && shadow) {
      if (t.interpreter) add("interpreter_ready");
      if (c.state==="waiting") add("waitlist");
      if (scheduling && c.state==="booked") {add("check_in",""); add("no_show");}
    }
    if (role==="lead" && shadow) {
      if (t.identity) {
        const node = form(article,v=>apply("verify",{...v,proxy:v.proxy||null}));
        patientFields(node,false); button(node,names.verify);
      } else if (t.consent) add("consent_verified","");
    }
    if (role==="schedule" && scheduling && ["waiting","booked","waitlist"].includes(c.state)) {
      if (!t.identity && !t.consent && !t.urgent && q.slots.length) {
        const action = c.state==="booked"?"move":"book";
        const node = form(article,v=>apply(action,v));
        field(node,"slot","Published slot",q.slots.map(s=>[s.id,s.day+" · "+s.time]));
        button(node,names[action]);
      }
      if (!q.slots.length) article.append(el("p","No published slots available."));
      if (c.state==="waiting") add("waitlist");
      add("cancel");
    }
    if (role==="nurse" && t.urgent) add("acknowledge","");
    if (role==="nurse" && t.follow_up) add("followed_up");
    if (role==="doctor" && scheduling && t.care) add("finish","");
    if (role==="audit" && t.review_access) add("review");
    $("cases").append(article);
  }
  $("log").replaceChildren();
  if (audit.length) $("log").append(el("h2","Recent access and changes"),...audit.map(a=>
    el("p",[date(a.at),a.actor,a.action,a.case].filter(Boolean).join(" · "),"meta")));
}
$("start").onsubmit = e => { e.preventDefault(); run(async()=>{
  await api("session/start",{alias:$("start").elements.alias.value});
  $("verify").hidden=false;
  $("verify").elements.code.focus();
}); };
$("verify").onsubmit = e => { e.preventDefault(); run(async()=>{
  await api("session/verify",{code:$("verify").elements.code.value});
  $("verify").reset();
  tabs.postMessage("changed");
  await refresh();
}); };
$("logout").onclick = async()=>{
  reset(); tabs.postMessage("changed");
  try { await api("session/logout",{}); } catch {message("Sign-out unconfirmed. Close all workstation windows.");}
};
$("refresh").onclick=()=>run(refresh);
tabs.onmessage=()=>reset();
window.addEventListener("pagehide",reset);
window.addEventListener("pageshow",()=>run(async()=>{
  try { await refresh(); } catch(e) { if (e.message !== "Sign in required") throw e; }
}));

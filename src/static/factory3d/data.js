// Sample factory for previewing the 3D dashboard without the controller.
//
// It answers the same URLs with the same JSON shapes as src/controller.py
// (/clock, /machines, /meter, /schedule, /approvals, /history,
// /weather/events, /downtime, /tick, /reset, /solar/sync), so wiring the page
// to the real factory later only means switching the source in app.js.
// Nothing here talks to the network.

const FACTORY = {
  start: "2026-12-16T08:00",
  machines: [
    { id: "M1", power_kw: 10, units_per_hour: 50 },
    { id: "M2", power_kw: 15, units_per_hour: 70 },
    { id: "M3", power_kw: 8, units_per_hour: 40 },
    { id: "M4", power_kw: 12, units_per_hour: 60 },
  ],
};

// Clear-sky December solar for the 80 kW array in Irbid (kW by hour).
const SOLAR_BY_HOUR = {
  7: 3, 8: 13, 9: 28, 10: 41, 11: 51, 12: 55, 13: 52, 14: 43, 15: 30, 16: 14, 17: 3,
};

const SAMPLE_JOBS = [
  ["M1", "ORD-2", "مخبز السلام", 200, "2026-12-16T09:00", "2026-12-16T13:00"],
  ["M1", "ORD-6", "أم خالد", 150, "2026-12-16T13:00", "2026-12-16T16:00"],
  ["M2", "ORD-3", "شركة النور", 420, "2026-12-16T10:00", "2026-12-16T16:00"],
  ["M2", "ORD-8", "شركة الريادة", 140, "2026-12-17T09:00", "2026-12-17T11:00"],
  ["M3", "ORD-5", "مطبعة الشرق", 160, "2026-12-16T12:00", "2026-12-16T16:00"],
  ["M4", "ORD-1", "أبو محمد", 300, "2026-12-16T09:00", "2026-12-16T14:00"],
  ["M4", "ORD-7", "مصنع الأمل", 180, "2026-12-16T14:00", "2026-12-16T17:00"],
  ["M4", "ORD-10", "مؤسسة البركة", 240, "2026-12-17T10:00", "2026-12-17T14:00"],
];

const pad = (n) => String(n).padStart(2, "0");

export function iso(date) {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:00`;
}

export function addHours(value, hours) {
  const d = new Date(value);
  d.setHours(d.getHours() + hours);
  return iso(d);
}

class RequestError extends Error {}

export class SampleFactory {
  constructor() {
    this.reset(FACTORY.start);
  }

  reset(clock) {
    this.clock = clock;
    this.startClock = clock;
    this.events = [];
    this.eventNumber = 0;
    this.history = [];
    this.approvals = [
      { approval_id: "APR-sample01", approved_at: "2026-12-16T07:00", plan_id: "PLAN-sample", used: true },
    ];
    this.downtime = [
      { id: "DT-1", machine_id: "M3", start: "2026-12-16T08:00", end: "2026-12-16T11:00", reason: "صيانة دورية" },
    ];
    this.jobs = SAMPLE_JOBS.map(([machine_id, order_id, order_name, units, start_at, end_at]) => ({
      machine_id, order_id, order_name, units, start_at, end_at,
      plan_id: "PLAN-sample", remaining: units, produced: 0,
    }));
    this.lastFinished = {};
  }

  downAt(machineId, hour) {
    return this.downtime.find(
      (d) => d.machine_id === machineId && d.start <= hour && (d.end === null || hour < d.end),
    ) || null;
  }

  weatherPercent(hour) {
    const active = this.events.filter((e) => e.start <= hour && hour < e.end);
    return active.length ? active[active.length - 1].percent : null;
  }

  solarAt(hour) {
    const h = Number(hour.slice(11, 13));
    const base = SOLAR_BY_HOUR[h] || 0;
    const percent = this.weatherPercent(hour);
    return Math.round(base * (percent == null ? 100 : percent) / 10) / 10;
  }

  queueOf(machineId) {
    return this.jobs
      .filter((j) => j.machine_id === machineId && j.remaining > 0)
      .sort((a, b) => a.start_at.localeCompare(b.start_at));
  }

  // A job is producing when its start is reached, units remain, and the
  // machine works (the same rule as the controller).
  isRunning(job, hour) {
    return job.start_at <= hour && job.remaining > 0 && !this.downAt(job.machine_id, hour);
  }

  machineView(machine) {
    const queue = this.queueOf(machine.id);
    const current = queue[0] || null;
    const stop = this.downAt(machine.id, this.clock);
    let status = "idle";
    if (stop) status = "down";
    else if (current && current.start_at <= this.clock) status = "running";
    else if (current) status = "scheduled";
    else if (this.lastFinished[machine.id]) status = "done";
    return {
      id: machine.id,
      power_kw: machine.power_kw,
      units_per_hour: machine.units_per_hour,
      status,
      job: current ? current.order_id : null,
      job_name: current ? current.order_name : null,
      remaining: current ? current.remaining : 0,
      start_at: current ? current.start_at : (this.lastFinished[machine.id] || null),
      down: Boolean(stop),
      down_until: stop ? stop.end : null,
      down_reason: stop ? stop.reason : null,
    };
  }

  jobView(job) {
    return {
      machine_id: job.machine_id, order_id: job.order_id, order_name: job.order_name,
      plan_id: job.plan_id, units: job.units, remaining: job.remaining,
      start_at: job.start_at, end_at: job.end_at, started: job.produced > 0 || job.start_at <= this.clock,
    };
  }

  meter() {
    const load = FACTORY.machines
      .filter((m) => this.machineView(m).status === "running")
      .reduce((sum, m) => sum + m.power_kw, 0);
    const solar = this.solarAt(this.clock);
    return { load_kw: load, solar_kw: solar, grid_kw: Math.max(0, Math.round((load - solar) * 10) / 10) };
  }

  tick(hours) {
    if (!Number.isInteger(hours) || hours < 1 || hours > 168) throw new RequestError("hours must be 1 to 168");
    for (let i = 0; i < hours; i += 1) {
      const hour = this.clock;
      for (const machine of FACTORY.machines) {
        const job = this.queueOf(machine.id)[0];
        if (!job || !this.isRunning(job, hour)) continue;
        const made = Math.min(machine.units_per_hour, job.remaining);
        job.remaining -= made;
        job.produced += made;
        if (job.remaining === 0) {
          const finished = addHours(hour, 1);
          this.history.push({
            machine_id: machine.id, order_id: job.order_id, order_name: job.order_name,
            units: job.units, finished_at: finished,
          });
          this.lastFinished[machine.id] = finished;
        }
      }
      this.clock = addHours(this.clock, 1);
    }
    return { clock: this.clock };
  }

  async get(path) {
    const url = new URL(path, "http://sample");
    switch (url.pathname) {
      case "/clock": return { clock: this.clock, start: this.startClock };
      case "/machines": return { machines: FACTORY.machines.map((m) => this.machineView(m)) };
      case "/meter": return this.meter();
      case "/approvals": return { approvals: this.approvals };
      case "/history": return { history: this.history };
      case "/weather/events": return { events: this.events };
      case "/downtime": return { clock: this.clock, downtime: this.downtime };
      case "/schedule":
        return {
          clock: this.clock,
          machines: FACTORY.machines.map((m) => {
            const queue = this.queueOf(m.id).map((j) => this.jobView(j));
            const view = this.machineView(m);
            return { id: m.id, status: view.status, current: view.status === "running" ? queue[0] : null, queue };
          }),
        };
      default: throw new RequestError(`unknown path ${url.pathname}`);
    }
  }

  async send(method, path, body = {}) {
    const url = new URL(path, "http://sample");
    if (method === "POST" && url.pathname === "/tick") return this.tick(Number(body.hours ?? 1));
    if (method === "POST" && url.pathname === "/reset") {
      this.reset(body.clock || this.startClock);
      return { clock: this.clock };
    }
    if (method === "POST" && url.pathname === "/solar/sync") {
      return { source: "open-meteo", weather_event_percent: this.weatherPercent(this.clock) };
    }
    if (method === "POST" && url.pathname === "/weather/events") {
      const { start, end } = body;
      const percent = Number(body.percent);
      if (!start || !end || end <= start) throw new RequestError("end must be after start");
      if (!(percent >= 0 && percent <= 300)) throw new RequestError("percent must be 0 to 300");
      this.eventNumber += 1;
      const event = { id: `EV-${this.eventNumber}`, start: start.slice(0, 13) + ":00", end: end.slice(0, 13) + ":00", percent };
      this.events.push(event);
      return { event, events: this.events };
    }
    if (method === "DELETE" && url.pathname === "/weather/events") {
      this.events = [];
      return { events: [] };
    }
    if (method === "DELETE" && url.pathname.startsWith("/weather/events/")) {
      const id = decodeURIComponent(url.pathname.split("/").pop());
      const before = this.events.length;
      this.events = this.events.filter((e) => e.id !== id);
      if (this.events.length === before) throw new RequestError(`unknown event ${id}`);
      return { events: this.events };
    }
    throw new RequestError(`unknown request ${method} ${url.pathname}`);
  }
}

// The real factory, for later. Not used until the page is wired up.
export class LiveFactory {
  constructor(base = "") {
    this.base = base;
  }

  async get(path) {
    const response = await fetch(this.base + path, { cache: "no-store" });
    if (!response.ok) throw new Error(`${path} returned ${response.status}`);
    return response.json();
  }

  async send(method, path, body) {
    const response = await fetch(this.base + path, {
      method,
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      cache: "no-store",
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `${path} returned ${response.status}`);
    return data;
  }
}

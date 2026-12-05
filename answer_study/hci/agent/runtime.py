"""The live agent: one webcam emotion stream shared by every adaptive page that registers with it.

Each page section that can change look ("a page") registers once and then polls `decide()`. Everything the
agent does is logged in data/_live/<run>/ in the study's own formats:
  emotion.csv     the webcam emotion stream (as in a study session)
  decisions.csv   one row per look change, same columns as adaptations.csv + policy / reason / scores,
                  so live use can be added to the training data later (`python run.py train --include-live`)
  looks.csv       every look put on screen
With `log=False` the run folder is a temporary directory that is deleted on stop.
"""

import collections
import datetime as dt
import json
import random
import shutil
import tempfile
import threading
from pathlib import Path

from .. import adapt, content, paths
from ..clock import now
from ..sensing import Sensing
from ..storage import SCHEMAS, SNAPSHOT, SessionStore
from . import policy as policies

LIVE = paths.DATA / "_live"
DECISIONS = [*SCHEMAS["adaptations"], "policy", "reason", "scores", "page"]
HOLD_S = 5.0          # after the model decides to stay, don't ask it again for this long


class Page:
    def __init__(self, cid, adapter, content_id, query_type, url):
        self.cid, self.adapter = cid, adapter
        self.content_id, self.query_type, self.url = content_id, query_type, url
        self.looks = []                  # [look, t, reason, adaptation_id]
        self.adaptations = []
        self.pending = None
        self.hold_until = 0.0
        self.closed = False


class AgentRuntime:
    def __init__(self, cfg, sensors="config", policy="auto", log=True, seed=None):
        self.cfg = cfg
        self.agent_cfg = cfg.study.get("agent") or {}
        self.adapt_cfg = cfg.adaptation
        self.rng = random.Random(seed)
        self.policy, self.policy_note = policies.load(self.adapt_cfg, self.agent_cfg, policy, self.rng)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        self.log = log
        self.folder = (LIVE / stamp) if log else Path(tempfile.mkdtemp(prefix="genui-agent-"))
        self.store = SessionStore(self.folder)
        self.store.stream("decisions", DECISIONS)
        self.store.stream("looks")
        self.started = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        self.sensors_mode = sensors
        self.sensing = None
        self.pages = {}
        self.seq = 0
        self._lock = threading.RLock()
        self.t_zero = now()
        self.notes = collections.deque(maxlen=20)

    # ------------------------------------------------------------------ lifecycle
    def start(self):
        if self.sensors_mode != "off":
            devices = dict(self.cfg.devices)
            devices["eye_tracker"] = {"adapter": "none"}          # the agent only needs emotion
            self.sensing = Sensing(self.store, mode=self.sensors_mode, devices=devices)
            self.sensing.start()
        self._save()
        return self

    def stop(self):
        with self._lock:
            for page in list(self.pages.values()):
                self._close(page, {})
            if self.sensing is not None:
                self.sensing.stop()
            self._save()
            self.store.close()
        if not self.log:
            shutil.rmtree(self.folder, ignore_errors=True)

    def _save(self):
        self.store.write_json("run", {
            "started": self.started,
            "policy": self.policy.info(), "policy_note": self.policy_note, "sensors": self.sensors_mode,
            "sensor_info": self.sensing.info() if self.sensing is not None else {},
            "adaptation_rule": self.adapt_cfg, "pages": len(self.pages), "decisions": self.seq,
            "clock": {"t_zero": self.t_zero}})

    def note(self, msg):
        self.notes.append((dt.datetime.now().strftime("%H:%M:%S"), msg))

    # ------------------------------------------------------------------ emotion
    def samples(self, since):
        s = self.sensing.emotion if self.sensing is not None else None
        if s is None or not s.columns:
            return []
        return adapt.rows_as_dicts(s.columns, s.recent(since))

    def snapshot(self):
        t = now()
        return adapt.snapshot(self.samples(t - self.adapt_cfg["window"]), self.adapt_cfg)

    def frown(self, seconds=6.0):
        """Demo only (--sensors mock): the simulated face looks unhappy for a few seconds."""
        if self.sensing is None or self.sensors_mode != "mock":
            return {"ok": False, "error": "only with --sensors mock"}
        self.sensing.context.force_negative_until = now() + seconds
        return {"ok": True}

    def status(self):
        live = (self.sensing.live().get("emotion") if self.sensing is not None else None) or {}
        return {"ok": True, "policy": self.policy.info(), "policy_note": self.policy_note,
                "sensors": self.sensors_mode, "sensor_status": self.sensing.status() if self.sensing else [],
                "emotion": live, "window": self.snapshot(), "pages": sum(not p.closed for p in self.pages.values()),
                "decisions": self.seq, "log": paths.rel(self.folder) if self.log else None,
                "poll_ms": self.adapt_cfg["poll_ms"], "prompt": self.adapt_cfg["prompt"],
                "looks": [{"id": k, **v} for k, v in self.cfg.study["looks"].items()]}

    # ------------------------------------------------------------------ pages
    def register(self, content_id, query_type, looks, start_look=None, url=""):
        known = [lk for lk in looks if lk in self.cfg.looks]
        if len(known) < 2:
            return {"ok": False, "error": f"need at least 2 known looks, got {looks}"}
        start = start_look if start_look in known else known[0]
        with self._lock:
            cid = f"C{len(self.pages) + 1:03d}"
            adapter = policies.new_adapter(self.adapt_cfg, known, start, random.Random(self.rng.random()))
            page = Page(cid, adapter, content_id or cid, query_type or "other", url)
            self.pages[cid] = page
            self._look(page, start, "initial", "")
            return {"ok": True, "cid": cid, "start_look": start}

    def _page(self, cid):
        p = self.pages.get(cid)
        return p if p is not None and not p.closed else None

    def _look(self, page, look, reason, aid):
        t = now()
        page.looks.append([look, t, reason, aid])
        self.store.write("looks", [f"{t:.4f}", page.content_id, look, reason, aid])

    def _record(self, page, decision, trigger, t):
        self.seq += 1
        snap = decision.emotion
        rec = {"adaptation_id": f"L{self.seq:04d}", "t": t, "trigger": trigger, "from_look": page.adapter.current,
               "to_look": decision.to, "n_auto_before": page.adapter.n_auto,
               "response": "chosen" if trigger == "manual" else "", "response_t": "", "response_s": "",
               "policy": self.policy.name, "reason": decision.reason,
               "scores": json.dumps(decision.scores) if decision.scores else "",
               **{f"before_{k}": snap.get(k, "") for k in SNAPSHOT}}
        page.adaptations.append(rec)
        page.adapter.switched(decision.to, t, auto=trigger == "auto")
        self._look(page, decision.to, trigger, rec["adaptation_id"])
        return rec

    def decide(self, cid):
        with self._lock:
            page = self._page(cid)
            if page is None:
                return {"switch": False, "reason": "unknown page"}
            t = now()
            if page.pending is not None or t < page.hold_until:
                return {"switch": False, "reason": "waiting"}
            samples = self.samples(t - self.adapt_cfg["window"] - 1)
            d = self.policy.decide(samples, t, page.adapter, page.query_type)
            if not d.switch:
                if d.reason.startswith("model"):
                    page.hold_until = t + HOLD_S
                return d.as_json()
            rec = self._record(page, d, "auto", t)
            page.pending = rec["adaptation_id"]
            out = d.as_json()
            out["id"] = rec["adaptation_id"]
            return out

    def rank(self, cid):
        with self._lock:
            page = self._page(cid)
            if page is None:
                return {"ok": False}
            return {"ok": True, "scores": self.policy.rank(self.snapshot(), page.adapter, page.query_type)}

    def manual(self, cid, to):
        with self._lock:
            page = self._page(cid)
            if page is None or to not in page.adapter.looks or to == page.adapter.current:
                return {"ok": False}
            d = policies.Decision(True, to, page.adapter.current, "student asked", emotion=self.snapshot())
            rec = self._record(page, d, "manual", now())
            return {"ok": True, "id": rec["adaptation_id"]}

    def resolve(self, cid, aid, response):
        with self._lock:
            page = self._page(cid)
            rec = next((r for r in page.adaptations if r["adaptation_id"] == aid), None) if page else None
            if rec is None or response not in ("keep", "back", "none"):
                return {"ok": False}
            t = now()
            rec.update(response=response, response_t=f"{t:.4f}", response_s=round(t - rec["t"], 3))
            if response == "back":
                page.adapter.switched(rec["from_look"], t, auto=False)
                self._look(page, rec["from_look"], "back", aid)
            if page.pending == aid:
                page.pending = None
            return {"ok": True}

    def end(self, cid, outcome=None):
        with self._lock:
            page = self._page(cid)
            if page is None:
                return {"ok": False}
            self._close(page, outcome or {})
            return {"ok": True}

    def _close(self, page, outcome):
        if page.closed:
            return
        page.closed = True
        t_end = now()
        final = page.adapter.current
        for rec in page.adaptations:
            i = next((k for k, lk in enumerate(page.looks) if lk[3] == rec["adaptation_id"]), None)
            on_new = ""
            if i is not None:
                t1 = page.looks[i + 1][1] if i + 1 < len(page.looks) else t_end
                on_new = round(t1 - page.looks[i][1], 2)
            self.store.write("decisions", self._row(page, rec, on_new, final, outcome))
        self._save()

    def _row(self, page, rec, on_new, final, outcome):
        row = {"participant": "live", "query_id": page.content_id, "query_type": page.query_type, "attempt": 1,
               **rec, "t": f"{rec['t']:.4f}", "response": rec["response"] or "none",
               "time_on_new_look_s": on_new, "final_look": final,
               "satisfaction": outcome.get("satisfaction", ""), "preferred_look": outcome.get("preferred", ""),
               "quiz_correct": "", "page": page.url}
        return row

    # ------------------------------------------------------------------ content
    def study_content(self, query_id):
        if query_id not in self.cfg.queries:
            return None
        return content.client_view(query_id, self.cfg.looks)

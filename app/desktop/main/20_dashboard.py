from __future__ import annotations

from app.desktop.charts import (
    CRITICAL, GOOD, WARNING, ChartCard, ChartData, ColumnChart, LineChart, MeterList, Series, StatTile,
)

from app.desktop.theme import state_colour

# Lane states arrive as codes ("states") and are worded here, in the
# desktop's language; the words the server sends follow the site language.
LANE_STATE_WORDS = {
    "online": "Online", "offline": "Offline", "ready": "Ready", "degraded": "Degraded",
    "unknown": "Not set", "unassigned": "Not assigned", "other_gate": "Other gate",
}
DASHBOARD_REFRESH_MS = 15000
DASHBOARD_PERIOD_REFRESH_MS = 60000     # yesterday / 7 / 30 days change slowly
BACKUP_RECHECK_SECONDS = 300
LANE_STATE_COLOURS = {"online": "good", "ready": "good", "degraded": "warning", "offline": "bad"}
DASHBOARD_PERIODS = (("today", "Today"), ("yesterday", "Yesterday"), ("7d", "Last 7 days"), ("30d", "Last 30 days"))
COMPARED_WITH = {"today": "vs yesterday so far", "yesterday": "vs the day before",
                 "7d": "vs the 7 days before", "30d": "vs the 30 days before"}
TWO_COLUMNS_FROM = 980   # narrower than this, the charts stack in one column


def _change_text(change, period, *, lower_is_better=False):
    """'▲ 12% vs yesterday so far' in text colour; nothing when there is no base."""
    percent=(change or {}).get("percent")
    if percent is None:
        return ""
    arrow="▲" if percent > 0 else ("▼" if percent < 0 else "■")
    compared=screen_language.tr(COMPARED_WITH.get(period, ""))
    # +4500% reads as noise; "×46" says the same plainly.
    amount=f"×{round(percent / 100 + 1)}" if percent >= 900 else f"{abs(percent)}%"
    return f"{arrow} {amount} {compared}"


class Dashboard(QWidget):
    """The site at a glance: figures, traffic, money and gate health for one period.

    Read top to bottom: the headline figures, then when cars came and went and
    how full the site was, then the money, then whether the gates and cameras
    are healthy, then each lane now. One period selector drives everything
    except the live figures (cars inside now, lanes now).
    """

    def __init__(self):
        super().__init__(); self.layout=QVBoxLayout(self); self.layout.setSpacing(10)
        self.period="today"
        self._summary=None
        self._summary_supported=True

        # Period selector, last update and refresh: one row above everything.
        bar=QHBoxLayout(); bar.setSpacing(6)
        bar.addWidget(QLabel("Period"))
        self.period_buttons={}
        group=QButtonGroup(self); group.setExclusive(True)
        for key, label in DASHBOARD_PERIODS:
            button=QPushButton(label); button.setCheckable(True); button.setChecked(key==self.period)
            button.clicked.connect(lambda _checked=False, value=key: self.set_period(value))
            group.addButton(button); bar.addWidget(button); self.period_buttons[key]=button
        bar.addStretch(1)
        self.updated=FreshnessLabel(amber=60, red=300); bar.addWidget(self.updated)
        refresh=QPushButton("Refresh"); refresh.setObjectName("secondary"); refresh.clicked.connect(self.refresh)
        bar.addWidget(refresh)
        self.layout.addLayout(bar)
        content=QWidget()
        self.state=StatePanel(content, what="Dashboard", freshness=self.updated)
        self.layout.addWidget(self.state)
        self.layout=QVBoxLayout(content); self.layout.setContentsMargins(0,0,0,0); self.layout.setSpacing(10)
        self._failed={}                 # which of the three reads failed last time, and why

        # Headline figures, in one row.
        self.grid=QGridLayout(); self.grid.setSpacing(8); self.layout.addLayout(self.grid)
        self.tiles={}
        for key, caption in self._tile_captions():
            tile=StatTile(caption); self.tiles[key]=tile
            self.grid.addWidget(tile, 0, len(self.tiles)-1)

        # Charts: two per row on a wide screen, one per row on a narrow one.
        self.traffic=ChartCard("Entries and exits", ColumnChart())
        self.occupancy=ChartCard("Cars inside", LineChart(), "at the end of each hour")
        self.revenue=ChartCard("Money collected", ColumnChart())
        self.methods=ChartCard("By payment method", MeterList())
        self.decision_time=ChartCard("Gate decision time", LineChart(), "average per hour")
        self.gates=ChartCard("Gate decisions", MeterList())
        self.visitors=ChartCard("Who parked", MeterList())
        # The same splits as the back office's home page (/dashboard/breakdown).
        self.by_gate=ChartCard("Entries and exits by gate", MeterList())
        self.takers=ChartCard("By who took it", MeterList())
        self.money_gates=ChartCard("Money by entry gate", MeterList())
        self.leaks=ChartCard("Where money could leak", MeterList())
        self.leak_gates=ChartCard("Leaks by gate", MeterList(), "free, by hand, unpaid")
        self.leak_people=ChartCard("Opened by hand, by person", MeterList())
        self.leak_reasons=ChartCard("Opened by hand, by reason", MeterList())
        self.leak_hours=ChartCard("Leaks by hour of the day", ColumnChart(), "free, by hand and unpaid together")
        self.corrections=ChartCard("Plates corrected by a person", MeterList())
        self.breakdown_cards=[self.by_gate, self.takers, self.money_gates, self.leaks, self.leak_gates, self.leak_people,
                              self.leak_reasons, self.leak_hours, self.corrections]
        self.people_cards=[self.takers, self.leak_people]
        self.money_cards=[self.revenue, self.methods, self.takers, self.money_gates, self.leaks, self.leak_gates]
        self._people=False              # until the server says this person may see them
        self._breakdown_supported=True
        self._breakdown_loading=False
        self.cards=[self.traffic, self.by_gate, self.occupancy, self.visitors, self.revenue, self.methods, self.takers, self.money_gates,
                    self.leaks, self.leak_gates, self.leak_people, self.leak_reasons, self.leak_hours, self.corrections,
                    self.decision_time, self.gates]
        for card in self.cards:
            if isinstance(card.chart, MeterList):
                card.chart.setMinimumHeight(110)
        self.charts=QGridLayout(); self.charts.setSpacing(10)
        self.layout.addLayout(self.charts)
        self._columns=0
        self._place_cards()

        # Lanes now.
        lanes_title=QLabel("Lanes now"); lanes_title.setStyleSheet("font-weight:700")
        self.layout.addWidget(lanes_title)
        self.lanes=QTableWidget(0, 6)
        self.lanes.setHorizontalHeaderLabels(["Lane", "Camera", "Live video", "Plate recognition", "Barrier", "Last plate"])
        configure_table(self.lanes)
        self.lanes.setAccessibleName("Lane status")
        self.lanes.setMinimumHeight(110)
        self.layout.addWidget(self.lanes)
        self.alert=QLabel(""); self.alert.setWordWrap(True); self.layout.addWidget(self.alert)
        self.disk_problem=QLabel(""); self.disk_problem.setWordWrap(True); self.disk_problem.setVisible(False)
        self.layout.addWidget(self.disk_problem)
        self.backup_problem=QLabel(""); self.backup_problem.setWordWrap(True); self.backup_problem.setVisible(False)
        self.layout.addWidget(self.backup_problem)
        self.backup=QLabel(""); self.backup.setWordWrap(True); self.layout.addWidget(self.backup)
        backup_row=QHBoxLayout()
        self.open_reports=QPushButton("Open reports"); self.open_reports.clicked.connect(self._open_reports); self.open_reports.setVisible(False)
        self.snooze_backup=QPushButton("Remind me tomorrow"); self.snooze_backup.clicked.connect(self._snooze_backup); self.snooze_backup.setVisible(False)
        backup_row.addWidget(self.open_reports); backup_row.addWidget(self.snooze_backup); backup_row.addStretch()
        self.layout.addLayout(backup_row)
        self.layout.addStretch(1)
        self._workers=[]
        self._loading=False
        self._summary_loading=False
        # The page loaded once and then froze: an operator who opened it at
        # night still saw that night's last plate and counts the next day.
        self._auto=PageTimer(self, DASHBOARD_REFRESH_MS, self._auto_refresh)
        self._auto.start()
        self._summary_ticks=0
        QTimer.singleShot(0, self.refresh)

    # ---- layout ---------------------------------------------------------
    def _tile_captions(self):
        kind=deployment_kind()
        if kind in ("lpr", "security"):
            return [("cameras", "Cameras online"), ("entries", "Entries"), ("exits", "Exits"),
                    ("busiest", "Busiest time"), ("alerts", "Active notices")]
        if kind=="access":
            return [("inside", "Vehicles inside"), ("entries", "Entries"), ("exits", "Exits"),
                    ("cameras", "Cameras online"), ("busiest", "Busiest time")]
        return [("inside", "Vehicles inside"), ("entries", "Entries"), ("exits", "Exits"),
                ("revenue", "Money collected"), ("stay", "Average stay"), ("busiest", "Busiest time")]
    def _money_shown(self):
        return "revenue" in self.tiles
    def _visible_cards(self):
        hidden=[] if self._money_shown() else list(self.money_cards)
        if not self._breakdown_supported:
            hidden+=self.breakdown_cards
        elif not self._people:
            hidden+=self.people_cards
        return [c for c in self.cards if c not in hidden]
    def _place_cards(self, again=False):
        columns=2 if self.width() >= TWO_COLUMNS_FROM else 1
        if columns==self._columns and not again:
            return
        self._columns=columns
        for card in self.cards:
            self.charts.removeWidget(card)
        visible=self._visible_cards()
        for card in self.cards:
            card.setVisible(card in visible)
        for i, card in enumerate(visible):
            # An odd card out at the end takes the whole row, not half of it.
            span=columns if (i == len(visible) - 1 and i % columns == 0) else 1
            self.charts.addWidget(card, i // columns, i % columns, 1, span)
        for column in range(2):
            self.charts.setColumnStretch(column, 1 if column < columns else 0)
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_cards()

    # ---- loading ----------------------------------------------------------
    def showEvent(self, event):
        super().showEvent(event)
        self._place_cards()
        self.refresh()
    def _auto_refresh(self):
        if not self.isVisible():
            return
        self._summary_ticks+=1
        # Today follows every refresh; a closed period only once a minute.
        every=max(1, DASHBOARD_PERIOD_REFRESH_MS // max(1, DASHBOARD_REFRESH_MS))
        self.refresh(summary=self.period=="today" or self._summary_ticks % every == 0)
    def _keep(self, worker):
        self._workers.append(worker)
        worker.finished.connect(lambda w=worker: self._workers.remove(w) if w in self._workers else None)
    def set_period(self, period):
        if period==self.period:
            return
        self.period=period
        for key, button in self.period_buttons.items():
            button.setChecked(key==period)
        self.state.show_loading()       # the old charts stay until the new ones are here
        self._load_summary()
        self._load_breakdown()
    def _read(self, part, error=None):
        """One of the three reads ended. What loaded is shown; what did not is named."""
        if error is None:
            self._failed.pop(part, None)
        else:
            self._failed[part]=error
        if not self._failed:
            self.state.show_ready()
            return
        part, error=next(iter(self._failed.items()))
        self.state.what={"live": "Lanes and alerts not updated", "summary": "Figures not updated", "split": "Splits not updated"}[part]
        self.state.show_error(error, self.refresh)
    def refresh(self, summary=True):
        if not self.state.has_data:
            self.state.show_loading()
        if not self._loading:
            self._loading=True
            w=Worker(lambda: api.get("/dashboard"))
            w.done.connect(self._apply)
            w.failed.connect(lambda e, w=w: self._read("live", w.error or e))
            w.finished.connect(lambda: setattr(self, "_loading", False))
            self._keep(w); w.start()
        if summary:
            self._load_summary()
        # Longer to work out and slower to change: once a minute.
        if time.monotonic() - getattr(self, "_breakdown_at", -DASHBOARD_PERIOD_REFRESH_MS) >= DASHBOARD_PERIOD_REFRESH_MS / 1000:
            self._load_breakdown()
    def _load_breakdown(self):
        if self._breakdown_loading or not self._breakdown_supported or not self._summary_supported:
            return
        self._breakdown_loading=True
        self._breakdown_at=time.monotonic()
        period=self.period
        def finished():
            self._breakdown_loading=False
            if period != self.period:
                self._load_breakdown()          # another period was chosen meanwhile
        w=Worker(lambda: api.get(f"/dashboard/breakdown?period={period}", timeout=30))
        w.done.connect(lambda data, p=period: self._apply_breakdown(data, p))
        w.failed.connect(lambda e, w=w: self._breakdown_failed(w.error or e))
        w.finished.connect(finished)
        self._keep(w); w.start()
    def _breakdown_failed(self, error):
        if "404" in str(error) or "Not Found" in str(error):    # an older Site Service
            self._breakdown_supported=False
            self._place_cards(again=True)
            return
        self._read("split", error)
    def _load_summary(self):
        if self._summary_loading or not self._summary_supported:
            return
        self._summary_loading=True
        period=self.period
        w=Worker(lambda: api.get(f"/dashboard/summary?period={period}", timeout=20))
        w.done.connect(lambda data, p=period: self._apply_summary(data, p))
        w.failed.connect(lambda e, w=w: self._summary_failed(w.error or e))
        def finished():
            self._summary_loading=False
            if period != self.period:
                self._load_summary()            # another period was chosen meanwhile
        w.finished.connect(finished)
        self._keep(w); w.start()
    def _summary_failed(self, error):
        # An older Site Service has no summary: keep the live figures and lanes.
        if "404" in str(error) or "Not Found" in str(error):
            self._summary_supported=False
            for card in self.cards:
                card.setVisible(False)
            return
        self._read("summary", error)

    # ---- the live overview (/dashboard): lanes, alerts, figures as a fallback ----
    def _apply(self, data):
        data=data or {}
        self._live=data
        self._read("live")
        if data.get("cameras")==0 and not data.get("lanes") and not data.get("entries_today"):
            guide=self._open_checklist if api.can("settings.manage") else None
            self.state.show_setup("No gate or camera is set up yet. " + ("The checklist shows what to do, in order."
                                  if guide else "Ask an administrator to finish the setup."), ("Open the setup checklist", guide) if guide else None)
        if not self._summary_supported or self._summary is None:
            self._fill_tiles_from_live(data)
        else:
            self._set_tile("inside", data.get("vehicles_inside", 0),
                           f"{data.get('unpaid_active', 0)} " + screen_language.tr("not paid yet"))
        if "cameras" in self.tiles:
            self._set_tile("cameras", f"{data.get('sdk_connected', 0)} / {data.get('cameras', 0)}")
        if "alerts" in self.tiles:
            self._set_tile("alerts", len(data.get("alerts") or []))
        lanes=data.get("lanes") or []
        self.lanes.setRowCount(len(lanes))
        for r,lane in enumerate(lanes):
            states=lane.get("states") or {}
            cells=[lane.get("label") or lane.get("name") or ""]
            for key in ("camera", "live_video", "plate_recognition", "barrier"):
                code=states.get(key)
                cells.append(LANE_STATE_WORDS.get(code, str(code)) if code else str(lane.get(key) or ""))
            cells.append(lane.get("last_plate") or "—")
            for c,value in enumerate(cells):
                item=QTableWidgetItem(str(value))
                code=states.get(("camera", "live_video", "plate_recognition", "barrier")[c-1]) if 1 <= c <= 4 else None
                if code in LANE_STATE_COLOURS:
                    item.setForeground(QColor(state_colour(LANE_STATE_COLOURS[code])))
                self.lanes.setItem(r,c,item)
        self.lanes.setVisible(bool(lanes))
        rows_height=self.lanes.verticalHeader().defaultSectionSize() * max(1, len(lanes))
        self.lanes.setFixedHeight(min(360, self.lanes.horizontalHeader().sizeHint().height() + rows_height + 6))
        alerts=data.get("alerts") or []
        self.alert.setText("  ·  ".join(alerts) if alerts else "No hardware alerts.")
        disk=data.get("disk") or {}
        self.disk_problem.setText(disk.get("text") or "")
        self.disk_problem.setVisible(bool(disk.get("text")))
        self.disk_problem.setStyleSheet(f"color:{state_colour('bad' if disk.get('level') == 'critical' else 'warning')};font-weight:700")
        # Backup status changes daily at most; the figures refresh every 15 s.
        now=time.monotonic()
        if now - getattr(self, "_backup_checked_at", -BACKUP_RECHECK_SECONDS) >= BACKUP_RECHECK_SECONDS:
            self._backup_checked_at=now
            self._load_backup()
    def _set_tile(self, key, value, change=""):
        tile=self.tiles.get(key)
        if tile is not None:
            tile.show_value(value, change)
    def _fill_tiles_from_live(self, data):
        self._set_tile("inside", data.get("vehicles_inside", 0),
                       f"{data.get('unpaid_active', 0)} " + screen_language.tr("not paid yet"))
        self._set_tile("entries", data.get("entries_today", 0))
        self._set_tile("exits", data.get("exits_today", 0))
        self._set_tile("revenue", data.get("revenue_today_label") or money_label(data.get("revenue_today"), data.get("currency")))
    def _dashboard_stats(self, data):
        """The live figures as (caption, value) pairs; kept for older callers."""
        return [(tile.caption.text(), tile.value.text()) for tile in self.tiles.values()]

    # ---- the period summary (/dashboard/summary) -------------------------
    def _apply_summary(self, data, period):
        if period != self.period or not isinstance(data, dict):
            return
        self._summary=data
        self._read("summary")
        f=data.get("figures") or {}
        currency=data.get("currency") or ""
        labels=list(data.get("labels") or [])
        hourly=data.get("bucket")=="hour"
        self._set_tile("entries", (f.get("entries") or {}).get("value", 0), _change_text(f.get("entries"), period))
        self._set_tile("exits", (f.get("exits") or {}).get("value", 0), _change_text(f.get("exits"), period))
        revenue=f.get("revenue") or {}
        self._set_tile("revenue", revenue.get("label") or money_label(revenue.get("value"), currency),
                       _change_text(revenue, period))
        stay=f.get("average_stay") or {}
        self._set_tile("stay", stay.get("label") or "—", _change_text(stay, period))
        busiest=f.get("busiest") or ""
        self._set_tile("busiest", (f"{busiest}:00" if hourly and busiest else busiest) or "—",
                       screen_language.tr("most entries"))
        if "inside" in self.tiles:
            self._set_tile("inside", f.get("inside_now", 0),
                           f"{f.get('unpaid_inside', 0)} " + screen_language.tr("not paid yet"))
        axis=[f"{label}:00" if hourly else label for label in labels]
        traffic=data.get("traffic") or {}
        self.traffic.chart.set_data(ChartData(labels, [Series("Entries", traffic.get("entries") or [], 1),
                                                       Series("Exits", traffic.get("exits") or [], 2)]))
        self.traffic.fill_table(["Time", "Entries", "Exits"],
                                [[axis[i], v, (traffic.get("exits") or [0]*len(labels))[i]] for i, v in enumerate(traffic.get("entries") or [])])
        self.occupancy.note.setText(screen_language.tr("at the end of each hour" if hourly else "at the end of each day"))
        inside=traffic.get("inside") or []
        self.occupancy.chart.set_data(ChartData(labels, [Series("Cars inside", inside, 1)]))
        self.occupancy.fill_table(["Time", "Cars inside"], [[axis[i], "—" if v is None else v] for i, v in enumerate(inside)])
        money=data.get("money") or {}
        fmt=lambda value: money_label(value, currency)
        self.revenue.chart.set_data(ChartData(labels, [Series("Money collected", money.get("revenue") or [], 1, format=fmt)]))
        self.revenue.fill_table(["Time", "Money collected"], [[axis[i], fmt(v)] for i, v in enumerate(money.get("revenue") or [])])
        methods=money.get("methods") or []
        total=sum(m.get("amount", 0) for m in methods)
        self.methods.chart.set_rows([(m.get("method", ""), m.get("amount", 0),
                                      f"{m.get('label', '')} · {m.get('count', 0)}", None) for m in methods])
        self.methods.fill_table(["Method", "Payments", "Amount"], [[m.get("method"), m.get("count"), m.get("label")] for m in methods])
        failed=int(money.get("failed") or 0)
        self.methods.set_extra("  ·  ".join(text for text in (
            screen_language.tr("Total {}").format(fmt(total)) if total else "",
            screen_language.tr("{} payments failed or were cancelled.").format(failed) if failed else "") if text))
        health=data.get("health") or {}
        ms=health.get("decision_ms") or []
        self.decision_time.note.setText(screen_language.tr("average per hour" if hourly else "average per day"))
        self.decision_time.chart.set_data(ChartData(labels, [Series("Decision time", ms, 1, unit="ms")]))
        self.decision_time.fill_table(["Time", "Decision time"], [[axis[i], "—" if v is None else f"{v} ms"] for i, v in enumerate(ms)])
        decisions=health.get("decisions") or {}
        commands=health.get("gate_commands") or {}
        cams=health.get("cameras") or {}
        rows=[("Opened automatically", decisions.get("opened_automatically", 0), str(decisions.get("opened_automatically", 0)), GOOD),
              ("Opened by an operator", decisions.get("opened_by_operator", 0), str(decisions.get("opened_by_operator", 0)), WARNING),
              ("Held (not paid, no receipt…)", decisions.get("held", 0), str(decisions.get("held", 0)), None),
              ("Barrier commands failed", commands.get("failed", 0), str(commands.get("failed", 0)), CRITICAL)]
        self.gates.chart.set_rows(rows)
        self.gates.fill_table(["Decision", "Count"], [[screen_language.tr(n), t] for n, _v, t, _c in rows])
        self.gates.set_extra("  ·  ".join([
            screen_language.tr("Barrier opened by hand: {}").format(health.get("manual_opens", 0)),
            screen_language.tr("Cameras online: {} of {}").format(cams.get("online", 0), cams.get("enabled", 0)),
        ]))
        visitors=data.get("visitors") or []
        self.visitors.chart.set_rows([(VISITOR_KINDS.get(v.get("kind"), str(v.get("kind", "")).title()), v.get("count", 0),
                                       str(v.get("count", 0)), None) for v in visitors])
        self.visitors.fill_table(["Kind", "Entries"], [[screen_language.tr(VISITOR_KINDS.get(v.get("kind"), v.get("kind"))), v.get("count")] for v in visitors])

    # ---- the splits (/dashboard/breakdown) -------------------------------
    def _apply_breakdown(self, data, period):
        if period != self.period or not isinstance(data, dict) or "gates" not in data:
            return
        self._read("split")
        tr=screen_language.tr
        people=bool(data.get("people"))
        if people != self._people:
            self._people=people
            self._place_cards(again=True)
        money=data.get("money") or {}
        leaks=data.get("leaks") or {}
        gates=data.get("gates") or []
        self.by_gate.chart.set_rows([(f"{row['name']}, {tr(word).lower()}", row[key], str(row[key]), slot)
                                     for row in gates for key, word, slot in (("entries", "Entries", 1), ("exits", "Exits", 2))])
        self.by_gate.fill_table(["Gate", "Entries", "Exits"], [[row["name"], row["entries"], row["exits"]] for row in gates])
        self.by_gate.set_extra(tr("All gates: {} in, {} out").format(sum(r["entries"] for r in gates), sum(r["exits"] for r in gates)))
        for card, rows, heading in ((self.takers, money.get("taken_by"), "Taken by"), (self.money_gates, money.get("gates"), "Gate")):
            rows=rows or []
            card.chart.set_rows([(row["name"], row["value"], f"{row['label']} · {row['count']}", None) for row in rows])
            card.fill_table([heading, "Payments", "Amount"], [[tr(row["name"]), row["count"], row["label"]] for row in rows])
        ways=(("free", "Free exits"), ("manual", "Opened by hand"), ("unpaid", "Unpaid exits"))
        found=[(word, leaks.get(key) or {}) for key, word in ways]
        self.leaks.chart.set_rows([(word, way.get("count", 0), str(way.get("count", 0)), None) for word, way in found])
        dash=lambda part: (part or {}).get("label") or "—"
        self.leaks.fill_table(["Kind", "Count", "Owed", "Without an amount", "Estimate"],
                              [[tr(word), way.get("count", 0), dash(way.get("owed")), way.get("without_amount", "—"), dash(way.get("estimate"))] for word, way in found])
        notes=[tr("{} owed: {}").format(tr(word), way["owed"]["label"]) for word, way in found if (way.get("owed") or {}).get("value")]
        notes+=[tr("{} without an amount: {}, estimate {}").format(tr(word), way["without_amount"], way["estimate"]["label"])
                for word, way in found if (way.get("estimate") or {}).get("value")]
        if len(notes) and any((way.get("estimate") or {}).get("value") for _word, way in found):
            notes.append(tr("An estimate counts each case with the site's typical fee. It is not money that is known to be missing."))
        self.leaks.set_extra("\n".join(notes))
        rows=leaks.get("by_gate") or []
        self.leak_gates.chart.set_rows([(row["name"], row["free"] + row["manual"] + row["unpaid"], f"{row['free']} · {row['manual']} · {row['unpaid']}", None) for row in rows])
        self.leak_gates.fill_table(["Gate", *(word for _key, word in ways)], [[tr(row["name"]), row["free"], row["manual"], row["unpaid"]] for row in rows])
        for card, rows, heading in ((self.leak_people, leaks.get("by_person"), "Person"), (self.leak_reasons, leaks.get("by_reason"), "Reason")):
            rows=rows or []
            card.chart.set_rows([(row["name"], row["count"], str(row["count"]), None) for row in rows])
            card.fill_table([heading, "Count"], [[tr(row["name"]), row["count"]] for row in rows])
        hours=leaks.get("by_hour") or {}
        parts=[hours.get(key) or [0]*24 for key, _word in ways]
        names=[f"{hour:02d}" for hour in range(24)]
        self.leak_hours.chart.set_data(ChartData(names, [Series("Leaks", [sum(values) for values in zip(*parts)], 1)]))
        self.leak_hours.fill_table(["Time", *(word for _key, word in ways)], [[f"{names[i]}:00", *(values[i] for values in parts)] for i in range(24)])
        rows=leaks.get("plate_reading") or []
        self.corrections.chart.set_rows([(row["name"], row["percent"], f"{row['percent']}% · {row['corrected']} / {row['reads']}", None) for row in rows])
        self.corrections.fill_table(["Gate", "Reads", "Corrected", "%"], [[tr(row["name"]), row["reads"], row["corrected"], row["percent"]] for row in rows])
        self.corrections.set_extra(tr("Many corrections at one gate can mean a dirty or moved camera.") if rows else "")

    # ---- backup reminder -----------------------------------------------------
    def _load_backup(self):
        def failed(_message, _exc):
            self.backup.setText("")
            self.backup_problem.setVisible(False)
            self.open_reports.setVisible(False)
            self.snooze_backup.setVisible(False)
        run_task(self, lambda: api.get("/backup"), self._show_backup, on_error=failed)
    def _show_backup(self, status):
        status=status or {}
        due=bool(status.get("offline_due") or status.get("cloud_due"))
        bits=[]
        if status.get("offline_due"):
            bits.append(status.get("offline_message") or "")
        if status.get("cloud_due"):
            bits.append(status.get("cloud_message") or "Cloud backup is due.")
        self.backup.setText(" ".join(bit for bit in bits if bit))
        # A missing or bad backup stays on the screen: "Remind me tomorrow" is for the hand-made copy.
        problems=list(status.get("warnings") or [])
        self.backup_problem.setText("\n".join(problems))
        self.backup_problem.setStyleSheet(f"color:{state_colour('bad')};font-weight:700")
        self.backup_problem.setVisible(bool(problems))
        self.open_reports.setVisible(due or bool(problems))
        self.snooze_backup.setVisible(due)
    def _open_checklist(self):
        window=QWidget.window(self)
        row=window.page_row("Setup checklist") if hasattr(window, "page_row") else -1
        if row>=0:
            window.nav.setCurrentRow(row)
    def _open_reports(self):
        window=self.window()
        nav=getattr(window, "nav", None)
        if nav is None:
            return
        for i in range(nav.count()):
            if "report" in str(nav.item(i).data(Qt.ItemDataRole.UserRole) or nav.item(i).text()).lower():
                nav.setCurrentRow(i)
                return
    def _snooze_backup(self):
        run_task(self, lambda: api.post("/backup/snooze", {}), lambda _r: self._load_backup(),
                 buttons=self.snooze_backup, busy_text="Snoozing…", title="Backup")

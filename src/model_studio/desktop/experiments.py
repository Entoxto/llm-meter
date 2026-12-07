"""Research workspace presentation; its draft never mutates the launch screen."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import threading

from PySide6.QtCore import QTimer

from model_studio.configuration import LaunchConfig


def research_input(value):
    """Detach QML values and preserve integral JS Numbers as Python integers.

    Number(text) produces a double even for a whole number. Fractional values,
    booleans and strings remain unchanged so domain validation can reject them.
    """
    if hasattr(value, "toVariant"):
        value = value.toVariant()
    if isinstance(value, dict):
        return {key: research_input(item) for key, item in value.items()}
    if isinstance(value, list):
        return [research_input(item) for item in value]
    if type(value) is float and value.is_integer():
        return int(value)
    return value


def _mtp_control_pair(job, rows):
    """Show direct MTP evidence scoped to the saved winner and this job's measurements."""
    from model_studio.benchmarks.adaptive import _same_environment, _same_mtp_pair, _settings, _winner_eligible

    winner = next((row for row in rows if row["id"] == job.get("winner_result_id")), {})
    config = winner.get("config") or {}
    effective = winner.get("effective_config") or {}
    artifact = winner.get("artifact") or {}
    workload = winner.get("workload") or {}
    if (not _winner_eligible(winner) or config.get("managed") is not True
            or type(config.get("mtp")) is not bool or not workload.get("signature")
            or not artifact.get("identity_verified") or not artifact.get("digest")
            or type(effective.get("context")) is not int):
        return []

    def comparable(row):
        return (_winner_eligible(row) and row.get("adaptive_goal") == winner.get("adaptive_goal")
                and row.get("artifact") == artifact and row.get("workload") == workload
                and _same_environment(row.get("environment") or {}, winner.get("environment") or {}))

    steps = job.get("completed_steps") or []
    step_ids = {step.get("result_id") for step in steps if step.get("stage") != "confirmation"}
    paired = []
    for row in rows:
        other = row.get("config") or {}
        actual = row.get("effective_config") or {}
        if (row["id"] not in step_ids or not comparable(row)
                or type(other.get("mtp")) is not bool or other["mtp"] == config["mtp"]
                or not _same_mtp_pair(winner, row)
                or actual.get("mtp") != other["mtp"] or effective.get("mtp") != config["mtp"]
                or not _same_mtp_pair({"config": effective}, {"config": actual})):
            continue
        if other["mtp"] and actual.get("draft") != other.get("draft"):
            continue
        if config["mtp"] and effective.get("draft") != config.get("draft"):
            continue
        paired.append(row)
    if not paired:
        return []

    alternative = min(paired, key=lambda row: row["scenario_seconds"])
    by_id = {row["id"]: row for row in rows}
    repeats = [by_id[step["result_id"]] for step in reversed(steps)
               if step.get("stage") == "confirmation" and not step.get("reused") and step.get("result_id") in by_id]

    def metrics(row):
        return {"seconds": row["scenario_seconds"], "decode_tps": row.get("decode_tps"),
                "runs": len(row.get("runs") or []) or None}

    pair = []
    for row in sorted((winner, alternative), key=lambda row: row["config"]["mtp"]):
        sample = {"mtp": row["config"]["mtp"], "draft": row["config"].get("draft"), **metrics(row)}
        repeat = next((repeat for repeat in repeats
                       if repeat["id"] != row["id"] and comparable(repeat)
                       and _settings(repeat.get("config") or {}) == _settings(row["config"])
                       and _settings(repeat.get("effective_config") or {}) == _settings(row["effective_config"])), None)
        if repeat:
            sample["confirmation"] = metrics(repeat)
        pair.append(sample)
    return pair


def _mtp_time_assessment(pair):
    from model_studio.benchmarks.adaptive import _opencode_time_tied

    if len(pair) != 2:
        return ""
    off, on = pair
    measured_tied = _opencode_time_tied(off["seconds"], on["seconds"])
    off_repeat, on_repeat = off.get("confirmation"), on.get("confirmation")
    if not off_repeat or not on_repeat:
        return "tied" if measured_tied else "unconfirmed"
    repeated_tied = _opencode_time_tied(off_repeat["seconds"], on_repeat["seconds"])
    if measured_tied and repeated_tied:
        return "tied"
    if measured_tied or repeated_tied:
        return "unconfirmed"
    off_faster = off["seconds"] < on["seconds"]
    if off_faster != (off_repeat["seconds"] < on_repeat["seconds"]):
        return "unconfirmed"
    return "off_faster" if off_faster else "on_faster"


class ExperimentPresentation:
    def __init__(self, studio):
        self.studio = studio
        self.revision = 0
        self.history_revision = 0
        self.cancel_preview = threading.Event()
        self.timer = QTimer(studio)
        self.timer.setSingleShot(True)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.preview)
        studio._values.update(researchDraft={}, researchPreview={"status": "empty"},
                              historyModelId="", experimentResults=[], experimentJobs=[], experimentScope="model",
                              experimentVerdict={})

    @property
    def draft(self):
        return self.studio._values["researchDraft"]

    def ensure(self):
        if not self.draft:
            model = self.studio.selectedModel
            if not model.get("available") or not model.get("testable", True):
                model = next((m for m in self.studio.models
                             if m.get("available") and m.get("testable", True)), {})
            if model:
                self.select_model(model["id"])

    def select_model(self, model_id):
        s = self.studio
        model = next((dict(m) for m in s.models if m["id"] == model_id), {})
        if not model:
            return
        try:
            from runtime_profiles import model_key
            projector = next((v for p, v in s.settings.get("model_projectors", {}).items()
                if model_key(p) == model_key(model.get("path", ""))), "") if model.get("backend") == "gguf" else ""
            model["mmproj_path"] = projector = projector or model.get("projector_path", "")
            profile = s._profile(model)
            base = dict(context=32768, mtp=False, draft=2, reasoning="auto", reasoning_budget=None,
                        gpu_layers=99, kv_type="f16", vision=False)
            config = s._config(model, base, profile)
            previous = self.draft
            # Preserve explicit axes across a model change; unsupported selections are
            # explained by validation, never silently dropped.
            draft = dict(model_id=model_id, model_name=model.get("name", "Модель"),
                config=config.to_dict(), contexts=deepcopy(previous.get("contexts", [32768])),
                kv_types=deepcopy(previous.get("kv_types", ["f16"])),
                mtp_variants=deepcopy(previous.get("mtp_variants", [0])),
                checks=deepcopy(previous.get("checks", {"speed": True, "long_context": False})),
                runs=previous.get("runs", 1), skip_existing=previous.get("skip_existing", True),
                mode=previous.get("mode", "adaptive"), goal=previous.get("goal", "opencode"),
                budget_seconds=None, max_context=previous.get("max_context"),
                model_context_limit=model.get("context_limit"),
                capabilities=list(config.capabilities), mtp_reason=profile.get("mtp_reason", "MTP недоступен в этой среде."),
                vision_available=bool(projector), projector=projector,
                runtime_id=profile.get("id", ""), runtime_options=[])
            if config.managed:
                draft["runtime_options"] = [{"text": "Обычный llama.cpp", "value": ""}] + [
                    {"text": p.get("name", key), "value": key}
                    for key, p in s.settings.get("runtime_profiles", {}).items()]
            s._update(researchDraft=draft, historyModelId=model_id, selectedResult={},
                      experimentResults=[], experimentJobs=[], experimentScope="model", experimentVerdict={})
            self.invalidate()
            self.load_results()
            return True
        except (ValueError, TypeError) as exc:
            s._update(researchPreview={"status": "error", "error": str(exc)}, error=str(exc))

    def invalidate(self):
        self.revision += 1
        self.cancel_preview.set()
        self.studio._update(researchPreview={"status": "pending"})
        self.timer.start()

    def set_option(self, key, value):
        if key == "use_launch_config":
            self.copy_launch(copy_axes=False)
            return
        value = research_input(value)
        draft = deepcopy(self.draft)
        if not draft:
            return
        try:
            if key in ("contexts", "kv_types", "mtp_variants", "checks", "runs", "skip_existing", "mode", "goal", "budget_seconds", "max_context"):
                draft[key] = value
            elif key == "runtime_id":
                model = next(dict(m) for m in self.studio.models if m["id"] == draft["model_id"])
                settings = deepcopy(self.studio.settings)
                settings.setdefault("model_profiles", {})[model["path"]] = value
                # Remove alternate spellings of the same association.
                from runtime_profiles import model_key
                settings["model_profiles"] = {p: v for p, v in settings["model_profiles"].items()
                    if model_key(p) != model_key(model["path"])}
                if value:
                    settings["model_profiles"][model["path"]] = value
                profile = self.studio._profile(model, settings)
                from .controllers import normalize_profile
                extra, _, _ = normalize_profile(profile)
                draft["config"].update(executable=profile.get("executable", ""), extra_args=extra,
                    runtime_name=profile.get("name", "llama.cpp"), capabilities=profile.get("capabilities", []))
                draft.update(runtime_id=value, capabilities=profile.get("capabilities", []), mtp_reason=profile.get("mtp_reason", ""))
            elif key in ("reasoning", "reasoning_budget", "gpu_layers", "vision"):
                if key == "vision":
                    if value and not draft.get("vision_available"):
                        raise ValueError("Для этой модели не выбран модуль изображений.")
                    draft["config"]["mmproj"] = draft.get("projector", "") if value else ""
                else:
                    draft["config"][key] = value
                    if key == "reasoning":
                        draft["config"]["reasoning_budget"] = None
                    elif key == "reasoning_budget":
                        draft["config"].update(reasoning="on" if value else "auto", reasoning_budget=value or None)
            else:
                return
            self.studio._update(researchDraft=draft)
            self.invalidate()
        except (ValueError, TypeError, StopIteration) as exc:
            self.studio._update(error=str(exc))

    def copy_launch(self, *, copy_axes=True):
        try:
            config = self.studio._config()
            if config.model_id != self.draft.get("model_id") and not self.select_model(config.model_id):
                return
            draft = deepcopy(self.draft)
            draft["config"] = config.to_dict()
            profile = self.studio._profile(self.studio.selectedModel)
            draft.update(runtime_id=profile.get("id", ""), capabilities=list(config.capabilities),
                         mtp_reason=profile.get("mtp_reason", ""))
            if copy_axes:
                draft.update(contexts=[config.context], kv_types=[config.kv_type],
                             mtp_variants=[config.draft if config.mtp else 0])
                self.studio._update(researchDraft=draft, notice="Настройки запуска скопированы. Дальше они изменяются независимо.")
            else:
                self.studio._update(researchDraft=draft)
            self.invalidate()
        except (ValueError, TypeError) as exc:
            self.studio._update(error=str(exc))

    def plan(self):
        d = deepcopy(self.draft)
        config = LaunchConfig.from_dict(d["config"])
        if d["mode"] == "adaptive":
            return config, {key: d[key] for key in ("mode", "goal", "budget_seconds", "max_context",
                            "model_context_limit", "runs") if d.get(key) is not None} | {"acknowledged_external": True}
        plan = {k: d[k] for k in ("contexts", "kv_types", "mtp_variants", "checks", "runs", "skip_existing")}
        plan.update(scope="experiment", acknowledged_external=True)
        return config, plan

    def preview(self):
        if not self.draft or self.studio._closing:
            return
        self.timer.stop()
        revision = self.revision
        cancel = self.cancel_preview = threading.Event()
        try:
            config, plan = self.plan()
        except (ValueError, TypeError, KeyError) as exc:
            self.studio._update(researchPreview={"status": "error", "error": str(exc)})
            return
        def work():
            try:
                if plan.get("mode") == "adaptive":
                    from model_studio.benchmarks.adaptive import preview_adaptive
                    return {**preview_adaptive(self.studio.store, config, plan), "status": "ready"}
                from model_studio.benchmarks.experiment import preview_experiment
                return {**preview_experiment(self.studio.store, config, plan, cancel), "status": "ready"}
            except Exception as exc:
                return {"status": "error", "error": str(exc)}
        def done(value):
            if revision == self.revision and not cancel.is_set():
                self.studio._update(researchPreview=value)
        self.studio._submit("experiment_preview:" + str(revision), work, done)

    def start(self):
        s = self.studio
        if s.busy or s.researchPreview.get("status") != "ready":
            return
        config, plan = self.plan()
        adaptive = plan.get("mode") == "adaptive"
        if not adaptive:
            plan["preview_signature"] = s.researchPreview["signature"]
        revision = self.revision
        def begin():
            if revision != self.revision:
                s._update(error="Параметры изменились. Проверьте обновлённый план.")
                return
            from model_studio.benchmarks.research import run_research
            s._research_cancel = threading.Event()
            def done(job):
                self.finish_job(job, config.model_id)
                s._reload_history()
                self.load_results()
                self.invalidate()
            s._submit("research", lambda: run_research(s.core, s.store, config, plan,
                s._session_event, s._research_cancel), done, session=True)
        if s.session.get("status") == "ready" and (adaptive or s.researchPreview.get("checks_total", 0) > 0):
            s._confirmed_operation = begin
            s.confirmationRequested.emit("Исследование будет переключать конфигурации модели. Завершите запросы в чате и OpenCode. После исследования исходная сессия будет восстановлена.")
        else:
            begin()

    def finish_job(self, job, model_id):
        # A user may be reading a different model's history while this job finishes.
        plan = job.get("plan") or {}
        if self.studio.historyModelId == model_id and plan.get("mode") != "adaptive" and plan.get("scope") != "experiment":
            self.studio._update(research=job, experimentScope=job["id"])
        else:
            self.studio._update(research=job)

    def select_history_model(self, model_id):
        if not any(model["id"] == model_id for model in self.studio.models):
            return
        self.studio._update(historyModelId=model_id, experimentResults=[], experimentJobs=[],
                           experimentScope="model", selectedResult={}, experimentVerdict={})
        self.load_results()

    def set_scope(self, scope):
        self.studio._update(experimentScope=scope, selectedResult={}, experimentVerdict={})
        self.load_results()

    def load_results(self):
        s = self.studio
        self.history_revision += 1
        revision = self.history_revision
        model_id, scope = s.historyModelId, s.experimentScope
        models = deepcopy(s.models)
        def load():
            from model_studio.benchmarks.experiment import compose_evidence
            rows = [s._result_view(r, models, include_report=False) for r in s.store.results()]
            rows = [r for r in rows if (r.get("display_model_id") or r.get("model_id")) == model_id]
            jobs = [j for j in s.store.research_jobs() if (j.get("plan", {}).get("base_config") or {}).get("model_id") == model_id]
            from model_studio.benchmarks.deep_session_run import deep_session_supported, deep_session_summary

            if scope != "model":
                job = next((j for j in jobs if j["id"] == scope), {})
                if job.get("plan", {}).get("mode") == "adaptive":
                    from model_studio.benchmarks.adaptive import describe_adaptive_result
                    job.update(describe_adaptive_result(job, rows))
                    if job.get("plan", {}).get("goal") == "opencode":
                        winner = next((row for row in rows if row["id"] == job.get("winner_result_id")), None)
                        if winner:
                            job["deep_session_supported"] = deep_session_supported(winner)
                            job.update(deep_session_summary(winner, rows))
                    if job.get("selection_policy") == "opencode_interactive_v2":
                        pair = _mtp_control_pair(job, rows)
                        job.update(mtp_control_pair=pair, mtp_time_assessment=_mtp_time_assessment(pair))
                if job.get("plan", {}).get("scope") == "experiment":
                    by_id = {r["id"]: r for r in rows}
                    projected = []
                    steps = list({step["key"]: step for step in job.get("completed_steps", [])}.values())
                    used = {step.get(k) for step in steps for k in ("speed_result_id", "long_result_id")}
                    for step in steps:
                        speed = by_id.get(step.get("speed_result_id"), {})
                        long = by_id.get(step.get("long_result_id"), {})
                        base = deepcopy(speed or long)
                        if not base:
                            base = s._result_view({"id": step["key"], "model_id": model_id,
                                "config": step.get("config", {}), "status": step.get("status", "error")}, models, False)
                        base.update(long_context=long.get("long_context", {}),
                            speed_result_id=step.get("speed_result_id"), long_result_id=step.get("long_result_id"),
                            speed_created_at=speed.get("created_at"), long_created_at=long.get("created_at"),
                            reused=step.get("reused", False), speed_status=step.get("speed_status"),
                            long_status=step.get("long_status"), error=step.get("error") or base.get("error"),
                            status=step.get("status", base.get("status")))
                        projected.append(base)
                    rows = projected + [r for r in rows if r.get("research_id") == scope and r["id"] not in used]
                else:
                    ids = {step.get("result_id") for step in job.get("completed_steps", [])}
                    ids.update(job.get("deep_session_history_ids") or ())
                    rows = [r for r in rows if r.get("research_id") == scope or r["id"] in ids]
                    if job.get("selection_policy") == "opencode_interactive_v2":
                        from model_studio.benchmarks.recommendations import current_window_candidate
                        candidate = current_window_candidate(job, rows)
                        if candidate:
                            job["current_window_candidate"] = {
                                key: candidate.get(key) for key in ("id", "status", "context", "config", "scenario_seconds", "decode_tps")
                            }
            else:
                rows = compose_evidence(rows)
                attached = {r.get("long_result_id") for r in rows if r.get("summary")}
                rows = [r for r in rows if r["id"] not in attached or r.get("summary")]
                rows = [{**r, "speed_created_at": r.get("created_at") if r.get("summary") else None,
                    "long_created_at": (r.get("long_context_provenance") or {}).get("source_created_at", r.get("created_at"))}
                    for r in rows]
            from model_studio.benchmarks.recommendations import recommendations
            verdict = {card["key"]: card for card in recommendations(rows) if card["available"]}
            return {"rows": rows, "jobs": jobs, "verdict": verdict}
        def done(value):
            if revision == self.history_revision:
                s._update(experimentResults=value["rows"], experimentJobs=value["jobs"],
                          experimentVerdict=value["verdict"])
        s._submit("experiment_history:" + str(revision), load, done)

    def apply_result(self, result_id):
        row = next((r for r in self.studio.experimentResults if r["id"] == result_id), {})
        self.apply_saved_result(row)

    def apply_saved_result(self, row, after_apply=None):
        """Apply the same saved launch settings from research or a recommendation."""
        s = self.studio
        config = row.get("config") or {}
        if not config or row.get("status") not in ("completed", "complete"):
            s._update(error="Выберите завершённый замер.")
            return
        model_id = row.get("display_model_id") or row.get("model_id") or config.get("model_id")
        model = next((m for m in s.models if m["id"] == model_id), None)
        if not model or not model.get("available"):
            s._update(error="Модель этого замера больше не установлена.")
            return
        def apply():
            s._apply_launch_draft(model, config)
            s._update(selectedResult=s._result_view(row))
            if after_apply:
                after_apply()
            else:
                s._update(page=0, notice="Настройки перенесены на экран запуска. Нажмите «Запустить модель», когда будете готовы.")
        if config.get("managed"):
            from runtime_profiles import model_key
            from model_studio.benchmarks.moe_cache import expert_cache_mib, with_expert_cache_mib
            from .controllers import normalize_profile
            settings = deepcopy(s.settings)
            options = {"": {"executable": settings.get("server_exe", ""), "extra_args": []},
                       **settings.get("runtime_profiles", {})}
            executable = config.get("executable")
            wanted_args = tuple(config.get("extra_args", []))
            profiles = []
            for key, profile in options.items():
                if profile.get("executable") == executable:
                    try:
                        base_args, _, _ = normalize_profile(profile)
                    except (TypeError, ValueError):
                        continue
                    profiles.append((key, profile.get("name") or key, tuple(base_args)))
            profile_id = next((key for key, _, args in profiles if args == wanted_args), None)
            cache_override = None
            cache_mib = expert_cache_mib(wanted_args)
            if profile_id is None and cache_mib is not None:
                matches = [(key, name, args) for key, name, args in profiles
                           if with_expert_cache_mib(args, cache_mib) == wanted_args]
                named = [match for match in matches if match[1] == config.get("runtime_name")]
                if len(named) == 1 or len(matches) == 1:
                    profile_id, _, base_args = (named if len(named) == 1 else matches)[0]
                    cache_override = {"profile_id": profile_id, "executable": executable,
                                      "base_extra_args": list(base_args), "mib": cache_mib}
            if profile_id is None:
                s._update(error="Среда этого замера больше не настроена. Добавьте её в настройках приложения.")
                return
            settings["model_profiles"] = {p: v for p, v in settings.get("model_profiles", {}).items()
                if model_key(p) != model_key(model.get("path", ""))}
            if profile_id:
                settings["model_profiles"][model["path"]] = profile_id
            if config.get("mmproj"):
                settings.setdefault("model_projectors", {})[model["path"]] = config["mmproj"]
            if config.get("host"):
                settings["managed_host"] = config["host"]
            applied = settings.setdefault("applied_launch_profiles", {})[model_id] = {
                k: deepcopy(config[k]) for k in ("context", "mtp", "draft", "gpu_layers", "kv_type",
                                                  "reasoning", "reasoning_budget") if k in config
            } | {"vision": bool(config.get("mmproj"))}
            if cache_override is not None:
                applied["moe_cache_override"] = cache_override
            def done(_):
                s._values["settings"] = settings
                apply()
            s._submit("apply_saved_result", lambda: s.store.save_settings(settings), done)
        else:
            apply()

    def clone(self):
        s = self.studio
        job = next((j for j in s.experimentJobs if j["id"] == s.experimentScope), None)
        plan = deepcopy(job.get("plan", {})) if job else {}
        config = plan.get("base_config") or s.selectedResult.get("config")
        if not config:
            return
        model_id = config.get("model_id")
        if not self.select_model(model_id):
            return
        draft = deepcopy(self.draft)
        draft["config"] = deepcopy(config)
        for key in ("contexts", "kv_types", "mtp_variants", "checks", "runs", "skip_existing"):
            if key in plan:
                draft[key] = plan[key]
        draft["mode"] = "adaptive" if plan.get("mode") == "adaptive" else "manual"
        if draft["mode"] == "adaptive":
            draft.update(goal=plan.get("goal", "chat"), max_context=plan.get("max_context"))
        elif plan.get("scope") != "experiment":
            draft.update(contexts=plan.get("contexts", [config["context"]]), kv_types=[config.get("kv_type", "f16")],
                         mtp_variants=[config.get("draft", 2) if config.get("mtp") else 0])
        s._update(researchDraft=draft)
        self.invalidate()

    def report(self, scope, snapshot=None):
        """Read the complete saved set; never limit a report to loaded UI rows."""
        from model_studio.benchmarks.reports import reports_text, model_report_text, report_text, experiment_report_text
        s = self.studio
        snapshot = snapshot or self.report_snapshot()
        model_id = snapshot["model_id"]
        rows = [s._result_view(r, snapshot["models"], include_report=False) for r in s.store.results()]
        rows = [r for r in rows if (r.get("display_model_id") or r.get("model_id")) == model_id]
        title = next((m["name"] for m in snapshot["models"] if m["id"] == model_id), "Модель")
        if scope == "selected":
            row = next((r for r in rows if r["id"] == snapshot["selected"].get("id")), None)
            if row is None:
                raise ValueError("Выберите замер для копирования.")
            long_id = snapshot["selected"].get("long_result_id")
            proof = next((r for r in rows if r["id"] == long_id), None)
            if proof and proof["id"] != row["id"]:
                return reports_text([row, proof], "Выбранная конфигурация: скорость и отдельная проверка длинного входа")
            return report_text(row)
        if scope == "model":
            return model_report_text(rows, title, include_history=False)
        if scope == "history" or (scope == "shown" and snapshot["scope"] == "model"):
            return reports_text(rows, "Полная история модели · " + title)
        job = next((j for j in s.store.research_jobs() if j["id"] == snapshot["scope"]), None)
        if not job:
            raise ValueError("Выберите исследование.")
        if job.get("plan", {}).get("mode") == "adaptive":
            from model_studio.benchmarks.adaptive import describe_adaptive_result
            job.update(describe_adaptive_result(job, rows))
        ids = {step.get(k) for step in job.get("completed_steps", [])
               for k in ("result_id", "speed_result_id", "long_result_id")}
        rows = [r for r in rows if r["id"] in ids or r.get("research_id") == job["id"]]
        return experiment_report_text(rows, title, job) if scope == "study" else reports_text(rows, title, job)

    def report_snapshot(self):
        return deepcopy({"model_id": self.studio.historyModelId, "scope": self.studio.experimentScope,
                         "selected": self.studio.selectedResult, "models": self.studio.models})

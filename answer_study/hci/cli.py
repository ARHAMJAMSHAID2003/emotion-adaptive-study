import argparse
import shutil
import sys

from rich.table import Table

from . import config, export, paths, preflight
from .console import console


def cmd_check(args):
    results = preflight.run(sensors=not args.no_sensors, mock=args.mock)
    table = Table(show_edge=False, header_style="bold dim")
    for col in ("Check", "", "Detail"):
        table.add_column(col)
    style = {"ok": "[green]✔[/]", "warn": "[yellow]![/]", "fail": "[red]✘[/]"}
    for name, level, msg in results:
        table.add_row(name, style[level], msg)
    console.print(table)
    failed = [r for r in results if r[1] == "fail"]
    if failed:
        console.print(f"\n[red bold]{len(failed)} problem(s) to fix before running a participant.[/]")
        return 1
    console.print("\n[green bold]Ready.[/]")
    return 0


def cmd_session(args):
    from .browser import Browser
    from .sensing import Sensing, planned
    from .sensors import SensorError
    from .server import ServerThread, create_app
    from .session import Session, SessionExists

    cfg = config.load()
    plan = planned(cfg.devices, mode=args.sensors)
    try:
        session = Session(cfg, args.participant, fast=args.fast, pilot=args.pilot, resume=args.resume,
                          sensor_plan=plan, comparison=args.comparison)
    except (SessionExists, config.ConfigError, ValueError) as exc:
        console.print(f"[red]{exc}[/]")
        return 1

    def discard():
        session.store.close()
        if not args.resume:
            shutil.rmtree(session.folder, ignore_errors=True)
            parent = session.folder.parent
            if parent != paths.DATA and parent.exists() and not any(parent.iterdir()):
                parent.rmdir()

    p = session.plan
    console.print(f"[bold]{args.participant}[/]  query order: {' > '.join(p['order'])}")
    console.print("  starting looks: " + "  ".join(f"{q}={lk}" for q, lk in p["start_looks"].items()))
    if plan:
        console.print("Sensors start after participant consent.")
        sensing = Sensing(session.store, mode=args.sensors, devices=cfg.devices)
        try:
            if session.current > 0:
                sensing.start()
        except (SensorError, Exception) as exc:
            discard()
            console.print(f"[red]Sensors failed: {exc}[/]\nRun [bold]python run.py check[/], or try "
                          f"--sensors mock (simulated) / --sensors off (no webcam).")
            return 1
        session.attach_sensing(sensing)
    else:
        console.print("[yellow]No sensors: emotion is not recorded and answers only change on request.[/]")
    session._save()

    host, port = cfg.study["server"]["host"], cfg.study["server"]["port"]
    try:
        server = ServerThread(create_app(session), host, port).start()
    except RuntimeError as exc:
        if session.sensing is not None:
            session.sensing.stop()
        discard()
        console.print(f"[red]{exc}[/]")
        return 1

    browser = None
    if args.no_browser:
        console.print(f"Open [bold]{server.url}[/] in a browser.")
    else:
        browser = Browser(cfg.study.get("browser", "edge"), kiosk=not args.windowed).open(server.url)
    if plan:
        console.print(f"Researcher webcam view: [bold]{server.url}/monitor[/] (open it on your own screen only)")

    from .console import watch
    try:
        watch(session)
    except KeyboardInterrupt:
        session.abort("Ctrl+C in terminal")

    if session.status == "complete":
        console.print(f"\n[green bold]Session complete.[/] Data saved in [bold]{paths.rel(session.folder)}[/]")
        if browser:
            try:
                input("Press Enter to close the participant's browser … ")
            except (EOFError, KeyboardInterrupt):
                pass
    elif session.withdrawn:
        console.print(f"\n[yellow bold]Session {session.status}.[/] The participant's data was deleted, as they asked.")
    else:
        console.print(f"\n[yellow bold]Session {session.status}.[/] Partial data kept in "
                      f"[bold]{paths.rel(session.folder)}[/] (resume with --resume)")
    if browser:
        browser.close()
    server.stop()
    return 0


def cmd_preview(args):
    from .browser import Browser
    from .server import ServerThread, create_app

    cfg = config.load()
    host, port = cfg.study["server"]["host"], cfg.study["server"]["port"]
    server = ServerThread(create_app(cfg=cfg), host, port).start()
    url = f"{server.url}/review/"
    browser = None if args.no_browser else Browser(cfg.study.get("browser", "edge"), kiosk=False).open(url)
    console.print(f"Reviewing all answers at {url} (nothing is recorded). Ctrl+C to stop.")
    try:
        while server.thread.is_alive():
            server.thread.join(0.5)
    except KeyboardInterrupt:
        pass
    if browser:
        browser.close()
    server.stop()
    return 0


def cmd_camera(args):
    """Live webcam window with the emotion model (nothing recorded)."""
    from .monitor import camera_demo
    from .sensing import load_devices
    from .sensors import SensorError
    devices = load_devices()
    if args.index is not None:
        devices.setdefault("camera", {})["index"] = args.index
    try:
        camera_demo(devices)
    except SensorError as exc:
        console.print(f"[red]{exc}[/]")
        return 1
    return 0


def cmd_export(args):
    sessions, written = export.export_all(rebuild=args.rebuild)
    console.print(f"Exported {len(sessions)} session(s):")
    for path in written:
        console.print(f"  {paths.rel(path)}")
    return 0


def cmd_clean_pilot(args):
    if paths.PILOT.exists():
        shutil.rmtree(paths.PILOT)
        console.print("Removed data/_pilot/")
    else:
        console.print("Nothing to clean.")
    return 0


def cmd_train(args):
    """Train the look-scoring model on the study data (or on synthetic participants)."""
    import tempfile
    from pathlib import Path

    from .agent import dataset, model, synthetic

    tmp = None
    roots = [Path(r) for r in (args.data or [paths.DATA])]
    source = ", ".join(paths.rel(r) for r in roots)
    if args.synthetic:
        tmp = tempfile.TemporaryDirectory()
        synthetic.make(Path(tmp.name), n=args.synthetic, seed=args.seed)
        roots, source = [Path(tmp.name)], f"SYNTHETIC ({args.synthetic} fake participants, not study data)"
        console.print(f"[yellow]Training on {source}.[/]")
    df = dataset.build(roots, include_pilot=args.include_pilot, include_live=args.include_live)
    if df.empty:
        console.print(f"[red]No adaptations found under {source}.[/] Run sessions first, or try --synthetic 9.")
        return 1
    out = Path(args.out)
    try:
        meta = model.train(df, out, C=args.C, source=source)
    except ValueError as exc:
        console.print(f"[red]{exc}[/]")
        return 1
    finally:
        if tmp is not None:
            tmp.cleanup()
    m = meta["metrics"]
    console.print(f"Examples: {meta['examples_by_kind']}  from {m.get('participants', '?')} participant(s)")
    table = Table(show_edge=False, header_style="bold dim", title="Leave-participants-out evaluation")
    for col in ("Metric", "Model", "Baseline"):
        table.add_column(col)
    if "log_loss_model" in m:
        table.add_row("log loss (lower = better)", str(m["log_loss_model"]), f"{m['log_loss_constant']} (constant)")
    if m.get("top1_preferred_model") is not None:
        table.add_row(f"picks the look the student said helped most ({m['choice_sets']} queries)",
                      f"{m['top1_preferred_model']:.0%}",
                      f"{m['top1_preferred_popular_look']:.0%} popular · {m['top1_preferred_random_look']:.0%} random")
    console.print(table)
    if m.get("note"):
        console.print(f"[yellow]{m['note']}[/]")
    console.print("Strongest weights: " + ", ".join(f"{n} {w:+.2f}" for n, w in meta["strongest_weights"][:6]))
    console.print(f"[green]Saved[/] {paths.rel(out)} (+ .json with the metrics)")
    if args.synthetic and out.resolve() == model.DEFAULT_PATH.resolve():
        console.print("[yellow]This model was trained on synthetic data: retrain on real sessions before using it.[/]")
    return 0


def cmd_agent(args):
    """Run the live Generative-UI agent: webcam emotion + trained policy, for any page that loads its script."""
    from .agent.runtime import AgentRuntime
    from .agent.server import create_agent_app
    from .browser import Browser
    from .sensors import SensorError
    from .server import ServerThread

    cfg = config.load()
    agent_cfg = cfg.study.get("agent") or {}
    try:
        runtime = AgentRuntime(cfg, sensors=args.sensors, policy=args.policy or agent_cfg.get("policy", "auto"),
                               log=not args.no_log)
    except FileNotFoundError as exc:
        console.print(f"[red]No trained model: {exc}[/]  Run [bold]python run.py train[/] first, or use --policy rule.")
        return 1
    console.print(f"Policy: {runtime.policy_note}")
    if args.sensors != "off":
        console.print(f"Starting the emotion sensor ({args.sensors}) …")
    try:
        runtime.start()
    except (SensorError, Exception) as exc:
        console.print(f"[red]Sensor failed: {exc}[/]  Try --sensors mock (simulated) or --sensors off.")
        runtime.stop()
        return 1
    host, port = cfg.study["server"]["host"], args.port or agent_cfg.get("port", 8770)
    try:
        server = ServerThread(create_agent_app(runtime), host, port).start()
    except RuntimeError as exc:
        runtime.stop()
        console.print(f"[red]{exc}[/]")
        return 1
    console.print(f"Agent running at [bold]{server.url}[/]   demo portal: [bold]{server.url}/demo/[/]")
    console.print(f"Any page: <script type=\"module\" src=\"{server.url}/agent/genui-agent.js\"></script>")
    if runtime.log:
        console.print(f"Logging decisions to [bold]{paths.rel(runtime.folder)}[/] (--no-log to keep nothing)")
    if args.sensors == "mock":
        console.print("Simulated face: press [bold]Ctrl+Shift+F[/] on the page to make it frown.")
    browser = None if args.no_browser else Browser(cfg.study.get("browser", "edge"), kiosk=False).open(f"{server.url}/demo/")
    console.print("Ctrl+C to stop.")
    try:
        while server.thread.is_alive():
            server.thread.join(0.5)
    except KeyboardInterrupt:
        pass
    if browser:
        browser.close()
    server.stop()
    runtime.stop()
    console.print(f"Stopped after {runtime.seq} look change(s).")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="run.py", description="Emotion-adaptive Generative UI study")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("check", help="test config, answer content, browser and webcam")
    c.add_argument("--no-sensors", action="store_true", help="skip the webcam / emotion-model test")
    c.add_argument("--mock", action="store_true", help="test simulated sensors instead of the webcam")
    c.set_defaults(func=cmd_check)

    s = sub.add_parser("session", help="run one participant")
    s.add_argument("--participant", required=True, help="e.g. P01")
    s.add_argument("--comparison", action="store_true", help="randomly assign a model or popularity policy")
    s.add_argument("--sensors", choices=["config", "mock", "off"], default="config",
                   help="config: webcam as in config/devices.yaml (default); mock: simulated; off: none")
    s.add_argument("--fast", action="store_true", help="shorten every timing (testing only)")
    s.add_argument("--pilot", action="store_true",
                   help="save under data/_pilot/ and enable the simulated-frown key (Ctrl+Shift+F)")
    s.add_argument("--resume", action="store_true", help="continue an interrupted session")
    s.add_argument("--windowed", action="store_true", help="normal window instead of fullscreen kiosk")
    s.add_argument("--no-browser", action="store_true", help="don't open a browser (print the URL)")
    s.set_defaults(func=cmd_session)

    v = sub.add_parser("preview", help="review every answer in every look (nothing recorded)")
    v.add_argument("--no-browser", action="store_true")
    v.set_defaults(func=cmd_preview)

    w = sub.add_parser("camera", help="live webcam demo of the emotion model (nothing recorded)")
    w.add_argument("--index", type=int, help="camera index (default: config/devices.yaml)")
    w.set_defaults(func=cmd_camera)

    e = sub.add_parser("export", help="combine all participants into data/exports/")
    e.add_argument("--rebuild", action="store_true", help="rebuild every merged.csv first")
    e.set_defaults(func=cmd_export)

    k = sub.add_parser("clean-pilot", help="delete data/_pilot/")
    k.set_defaults(func=cmd_clean_pilot)

    t = sub.add_parser("train", help="train the Generative-UI agent's look-scoring model on the study data")
    t.add_argument("--data", nargs="*", help="folders with participant data (default: data/)")
    t.add_argument("--include-pilot", action="store_true", help="also use data/_pilot/ (dry runs)")
    t.add_argument("--include-live", action="store_true", help="also use data/_live/ (decisions logged by the agent)")
    t.add_argument("--synthetic", type=int, metavar="N", help="train on N fake participants instead (pipeline test)")
    t.add_argument("--seed", type=int, default=0, help="seed for --synthetic")
    t.add_argument("--C", type=float, default=0.05, help="inverse regularisation strength")
    t.add_argument("--out", default="models/genui_policy.joblib", help="where to save the model")
    t.set_defaults(func=cmd_train)

    a = sub.add_parser("agent", help="run the live emotion-adaptive agent for any web page (+ demo portal)")
    a.add_argument("--sensors", choices=["config", "mock", "off"], default="config",
                   help="config: webcam emotion model (default); mock: simulated face; off: no emotion")
    a.add_argument("--policy", choices=["auto", "rule", "model"], help="default: config/genui.yaml -> agent.policy")
    a.add_argument("--port", type=int, help="default: config/genui.yaml -> agent.port (8770)")
    a.add_argument("--no-log", action="store_true", help="keep no record of emotion or decisions")
    a.add_argument("--no-browser", action="store_true", help="don't open the demo page")
    a.set_defaults(func=cmd_agent)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except config.ConfigError as exc:
        console.print(f"[red]{exc}[/]")
        return 1


if __name__ == "__main__":
    sys.exit(main())

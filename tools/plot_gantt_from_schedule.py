import json
import argparse
from pathlib import Path
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches


def map_label(stage):
    t = stage.get("type")
    if t in {"load_wait", "unload_wait"}:
        return "Waiting"
    if t in {"load_op", "unload_op"}:
        return "Handling"
    if t in {"sail_to_unload", "sail_return"}:
        idx = stage.get("speed_index")
        return {0: "Low Speed", 1: "Medium Speed", 2: "Fast Speed"}.get(idx, "Medium Speed")
    return "Handling"


def to_int_if_whole(x):
    try:
        xf = float(x)
        return int(xf) if xf.is_integer() else xf
    except Exception:
        return x


def build_tasks_from_schedule(schedule_path: Path):
    data = json.loads(schedule_path.read_text(encoding="utf-8"))
    schedules = data.get("schedules", [])
    tasks = {}

    for sched in schedules:
        vessel_name = sched.get("vessel", {}).get("name", "UnknownVessel")
        segments = tasks.setdefault(vessel_name, [])
        for m in sched.get("missions", []):
            mid = m.get("mission_id")
            for st in m.get("stages", []):
                label = map_label(st)
                start = to_int_if_whole(st.get("start"))
                duration = to_int_if_whole(st.get("duration"))
                segments.append([f"m{mid}", start, duration, label])

    return tasks, data.get("meta", {})


def plot_tasks(tasks, title=None, save_path=None, show=True):
    colors = {
        "Handling": "#4B78A4",
        # Support both Fast/High naming, same color
        "Fast Speed": "#000000",
        "High Speed": "#000000",
        "Medium Speed": "#808080",
        # Support both Low/Slow naming, same color
        "Low Speed": "#D3D3D3",
        "Slow Speed": "#D3D3D3",
        "Waiting": "#E67E22",
    }

    fig, ax = plt.subplots(figsize=(14, 4))
    yticks, yticklabels = [], []

    # Compute max end time to set x-axis range
    max_time = 0
    items = list(tasks.items())
    for i, (vessel, segments) in enumerate(items):
        y = i
        yticks.append(y)
        yticklabels.append(vessel)
        for label, start, duration, task_type in segments:
            end = (start or 0) + (duration or 0)
            max_time = max(max_time, end)
            ax.barh(y, duration, left=start, height=0.6, color=colors.get(task_type, "#999999"), edgecolor="black")
            ax.text(start + duration / 2, y, label, ha="center", va="center",
                    color="white" if task_type == "Fast Speed" else "black", fontsize=12, fontweight="bold")

    # Legend
    legend_handles = [mpatches.Patch(color=colors[name], label=name) for name in [
        "Handling", "Waiting", "Fast Speed", "Medium Speed", "Low Speed"
    ]]
    ax.legend(handles=legend_handles, loc="upper right", fontsize=12)

    # Axes settings
    ax.set_xlabel("Time", fontsize=11)
    ax.set_yticks(yticks)
    ax.set_yticklabels(yticklabels, fontsize=12)

    # If the last segment of either of the top two vessels ends beyond 26, add extra padding
    extra_pad = 2
    try:
        need_extra = False
        for idx in (0, 1):
            if idx < len(items):
                segs = items[idx][1]
                if segs:
                    last_start = float(segs[-1][1])
                    last_duration = float(segs[-1][2])
                    last_end = last_start + last_duration
                    if last_end > 26:
                        need_extra = True
        if need_extra:
            extra_pad += 4
    except Exception:
        pass

    ax.set_xlim(0, max_time + extra_pad)
    ax.invert_yaxis()
    ax.grid(True, axis="x", linestyle="--", alpha=0.5)

    if title:
        ax.set_title(title)

    plt.tight_layout()

    if save_path:
        save_path = Path(save_path)
        save_path.parent.mkdir(parents=True, exist_ok=True)
        plt.savefig(save_path, dpi=200)
        print(f"Saved: {save_path}")

    if show:
        plt.show()
    else:
        plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description="Plot Gantt chart directly from schedule.json")
    parser.add_argument("--schedule", required=True, help="Path to *_schedule.json")
    parser.add_argument("--save", default=None, help="Path to save the image (PNG)")
    parser.add_argument("--no-show", action="store_true", help="Do not show the plot window")
    args = parser.parse_args()

    schedule_path = Path(args.schedule)
    tasks, meta = build_tasks_from_schedule(schedule_path)
    tag = meta.get("tag")
    gamma = meta.get("gamma")
    carbon = meta.get("carbon")

    title = f"Gantt - {tag} " if tag is not None else "Gantt"

    save = args.save
    if save is None:
        # default save path under images using tag
        base = tag or schedule_path.stem.replace("_schedule", "")
        save = Path("images") / f"gantt_{base}.png"

    plot_tasks(tasks, title=title, save_path=save, show=(not args.no_show))


if __name__ == "__main__":
    main()
"""QA checks for the OVRTX render product split of Isaac Lab 3.1.

A camera sensor renders the images of all environments into one tiled image. Above a renderer
buffer limit, the OVRTX renderer fails the frame. Isaac Lab then renders the camera sensor in
smaller groups of environments and logs a warning that names the group size. See the known issue
"Large RTX camera workloads can return black or corrupted images" in the Isaac Lab documentation.

Each case below builds the documented task ``Isaac-Cartpole-Camera`` with public configuration
fields only: the number of environments, the camera image size, and the per-camera render setting
for path-tracing samples per pixel. A case passes when the renderer behaves as the known issue
describes and every environment has a valid image.

Run from the Isaac Lab repository root. The script runs on Linux and Windows::

    uv run --extra ovrtx python qa_render_split.py --list
    uv run --extra ovrtx python qa_render_split.py --all
    uv run --extra ovrtx python qa_render_split.py --case many-spp --save_images

Every case runs in its own process, because a renderer keeps failed tries in the scene until the
process ends. Results go to ``--output_dir`` as one JSON file and one log file per case, plus
``summary.md``.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

TASK = "Isaac-Cartpole-Camera"
CAMERA = "tiled_camera"
DEFAULT_OVERRIDES = ("physics=newton_mjwarp", "renderer=ovrtx")
MAX_ENVS_ENV = "ISAAC_LAB_OVRTX_MAX_ENVS_PER_RENDER_PRODUCT"
SPLIT_WARNING = re.compile(r"now uses (\d+) render products with at most (\d+) environments each")
FAILED_FRAME = "failed to produce a frame"

BUFFER_LIMIT = 2**32
"""Bytes of the largest renderer buffer. Above it, the frame fails."""
BYTES_PER_INTERNAL_PIXEL = 64
"""Bytes per rendered pixel of the largest per-pixel buffer at one sample per pixel."""
BYTES_PER_SAMPLE = 28
"""Bytes per rendered pixel and path-tracing sample of the sample buffer."""
INTERNAL_SCALE = 0.5
"""Rendered pixels per output pixel along each axis.

The renderer upscales the image with DLSS. Its automatic mode renders a tiled image of several
million pixels at half the output size along each axis. Smaller images render at a larger scale.
"""


@dataclasses.dataclass(frozen=True)
class Case:
    name: str
    num_envs: int
    width: int
    height: int
    spp: int
    above_limit: bool
    summary: str
    dlss: bool = True
    """Whether the renderer upscales with DLSS. Without it, the renderer works at the output size."""

    @property
    def internal_scale(self) -> float:
        return INTERNAL_SCALE if self.dlss else 1.0

    @property
    def render_settings(self) -> dict[str, tuple[str, object]]:
        settings: dict[str, tuple[str, object]] = {}
        if self.spp != 1:
            settings["omni:rtx:rtpt:spp"] = ("Int", self.spp)
        if not self.dlss:
            settings["omni:rtx:post:aa:op"] = ("Token", "rtxaa")
        return settings


CASES = {
    case.name: case
    for case in (
        Case("baseline", 512, 100, 100, 1, False, "Task defaults. The whole camera sensor fits in one render product."),
        Case(
            "many-spp",
            512,
            128,
            128,
            100,
            True,
            "Path-tracing samples per pixel push the sample buffer over the limit.",
        ),
        Case(
            "many-envs",
            12288,
            150,
            150,
            1,
            True,
            "Many environments with small images push the tiled image over the limit.",
        ),
        Case(
            "large-resolution",
            144,
            1400,
            1400,
            1,
            True,
            "Few environments with large images push the tiled image over the limit.",
        ),
    )
}
OUT_OF_MEMORY_MARKERS = ("Out of GPU memory", "ERROR_OUT_OF_DEVICE_MEMORY", "NGX CreateFeature failed")


def custom_case(args: argparse.Namespace) -> Case:
    """Build the ``custom`` case from the command line, for probing a GPU with other sizes."""
    case = Case(
        "custom",
        args.num_envs,
        args.width,
        args.height,
        args.spp,
        False,
        "Sizes from the command line.",
        not args.no_dlss,
    )
    e = estimate(case)
    above = max(e["pixel_buffer_gib"], e["sample_buffer_gib"]) * 2**30 >= BUFFER_LIMIT
    return dataclasses.replace(case, above_limit=above)


def tile_layout(num_envs: int) -> tuple[int, int]:
    """Return the columns and rows of tiles in the tiled image of ``num_envs`` environments."""
    columns = math.ceil(math.sqrt(num_envs))
    return columns, math.ceil(num_envs / columns)


def estimate(case: Case, num_envs: int | None = None) -> dict:
    """Estimate the renderer buffers of a camera sensor, or of a group of ``num_envs`` environments."""
    num_envs = case.num_envs if num_envs is None else num_envs
    columns, rows = tile_layout(num_envs)
    output_pixels = columns * case.width * rows * case.height
    internal_pixels = output_pixels * case.internal_scale**2
    return {
        "num_envs": num_envs,
        "tiles": f"{columns}x{rows}",
        "image": f"{columns * case.width}x{rows * case.height}",
        "pixel_buffer_gib": internal_pixels * BYTES_PER_INTERNAL_PIXEL / 2**30,
        "sample_buffer_gib": internal_pixels * BYTES_PER_SAMPLE * case.spp / 2**30,
    }


def expected_groups(case: Case) -> int:
    """Return the group size the search should find: half the environments until the buffers fit."""
    num_envs = case.num_envs
    while max(estimate(case, num_envs)[k] for k in ("pixel_buffer_gib", "sample_buffer_gib")) * 2**30 >= BUFFER_LIMIT:
        num_envs = math.ceil(num_envs / 2)
    return num_envs


def list_cases() -> None:
    print(
        f"{'case':18} {'envs':>6} {'image':>9} {'spp':>4} {'dlss':>4} {'tiles':>8} {'tiled image':>13}"
        f" {'pixel buffer':>13} {'sample buffer':>14} {'expected group':>14}"
    )
    for case in CASES.values():
        e = estimate(case)
        group = expected_groups(case)
        print(
            f"{case.name:18} {case.num_envs:>6} {case.width:>4}x{case.height:<4} {case.spp:>4}"
            f" {'on' if case.dlss else 'off':>4} {e['tiles']:>8} {e['image']:>13}"
            f" {e['pixel_buffer_gib']:>9.2f} GiB {e['sample_buffer_gib']:>10.2f} GiB"
            f" {group if case.above_limit else 'no split':>14}"
        )
    print(
        f"\nA buffer of {BUFFER_LIMIT / 2**30:.0f} GiB or more fails the frame."
        f" With DLSS, the estimates assume an internal scale of {INTERNAL_SCALE}."
    )


# --------------------------------------------------------------------------------------------------------------------
# Child process: one case
# --------------------------------------------------------------------------------------------------------------------


def run_case(case: Case, args: argparse.Namespace, hydra_args: list[str]) -> dict:
    """Run one case in this process and return its measurements."""
    import logging

    import gymnasium as gym
    import torch

    import isaaclab_tasks  # noqa: F401
    from isaaclab.app import launch_simulation
    from isaaclab_tasks.utils import resolve_task_config

    result: dict = {"case": case.name, "max_envs_setting": os.environ.get(MAX_ENVS_ENV, ""), "hydra": hydra_args}
    warnings: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            warnings.append(record.getMessage())

    capture = Capture(level=logging.WARNING)
    logging.getLogger("isaaclab_ov").addHandler(capture)

    env_cfg, _ = resolve_task_config(TASK, None, overrides=hydra_args)
    env_cfg.seed = 42
    env_cfg.scene.num_envs = case.num_envs
    camera_cfg = getattr(env_cfg.scene, CAMERA)
    camera_cfg.width, camera_cfg.height = case.width, case.height
    camera_cfg.render_settings = {**camera_cfg.render_settings, **case.render_settings}
    result["renderer_cfg"] = type(camera_cfg.renderer_cfg).__name__
    result["physics_cfg"] = type(env_cfg.sim.physics).__name__
    # One renderer log per case. The renderer rewrites its log file when it starts.
    ovrtx_log = Path(args.output_dir) / f"{case.name}.ovrtx.log"
    if hasattr(camera_cfg.renderer_cfg, "log_file_path"):
        camera_cfg.renderer_cfg.log_file_path = str(ovrtx_log)

    torch.manual_seed(42)
    started = time.perf_counter()
    try:
        with launch_simulation(env_cfg, args):
            env = gym.make(TASK, cfg=env_cfg)
            try:
                env.reset()
                result["seconds_to_first_reset"] = round(time.perf_counter() - started, 1)
                step_times = []
                for _ in range(args.num_steps):
                    actions = 2 * torch.rand(env.action_space.shape, device=env.unwrapped.device) - 1
                    step_started = time.perf_counter()
                    with torch.inference_mode():
                        env.step(actions)
                    torch.cuda.synchronize()
                    step_times.append(time.perf_counter() - step_started)
                result["step_seconds"] = [round(t, 3) for t in step_times]
                output = env.unwrapped.scene[CAMERA].data.output["rgb"]
                images = output.torch if hasattr(output, "torch") else output
                result["images"] = check_images(images)
                if args.save_images:
                    result["image_files"] = save_images(images, Path(args.output_dir) / case.name)
            finally:
                env.close()
    except Exception as error:  # noqa: BLE001 - the error is the measurement
        # Isaac Lab adds its explanation of a failed frame as a note, which str(error) does not show.
        result["error"] = f"{type(error).__name__}: {error}"
        result["error_notes"] = list(getattr(error, "__notes__", []))
    result["seconds_total"] = round(time.perf_counter() - started, 1)
    result["split_warnings"] = [w for w in warnings if SPLIT_WARNING.search(w)]
    result["other_warnings"] = [w[:300] for w in warnings if not SPLIT_WARNING.search(w)]
    match = next((SPLIT_WARNING.search(w) for w in result["split_warnings"]), None)
    if match:
        result["num_render_products"], result["envs_per_render_product"] = int(match.group(1)), int(match.group(2))
    if ovrtx_log.is_file():
        lines = ovrtx_log.read_text(encoding="utf-8", errors="replace").splitlines()
        keys = ("limit", FAILED_FRAME, "sample buffer", "[Error]")
        result["ovrtx_log"] = str(ovrtx_log)
        result["ovrtx_log_lines"] = [line[:400] for line in lines if any(k in line for k in keys)][:40]
        result["gpu_memory_exhausted"] = any(marker in line for line in lines for marker in OUT_OF_MEMORY_MARKERS)
    return result


def check_images(images) -> dict:
    """Return per-environment image statistics. Each environment must show the scene, not a black tile."""
    import torch

    pixels = images.reshape(images.shape[0], -1).float()
    maxima = pixels.max(dim=1).values
    lit_fraction = (pixels > 0).float().mean(dim=1)
    means = pixels.mean(dim=1)
    median = means.median()
    return {
        "shape": list(images.shape),
        "dtype": str(images.dtype),
        "finite": bool(torch.isfinite(pixels).all()),
        "num_envs": int(images.shape[0]),
        "num_black_envs": int((maxima == 0).sum()),
        "num_faint_envs": int(((maxima < 16) | (lit_fraction < 0.002)).sum()),
        "num_outlier_envs": int(((means < median / 4) | (means > median * 4)).sum()),
        "mean_min_max": [round(means.min().item(), 2), round(means.max().item(), 2)],
        "lit_fraction_min_max": [round(lit_fraction.min().item(), 4), round(lit_fraction.max().item(), 4)],
    }


def save_images(images, folder: Path) -> list[str]:
    """Save the first, middle and last environment tiles and a grid of up to 64 environments."""
    import numpy as np

    folder.mkdir(parents=True, exist_ok=True)
    count = images.shape[0]
    picks = sorted({0, count // 2, count - 1})
    grid_count = min(64, count)
    grid_ids = np.linspace(0, count - 1, grid_count).round().astype(int)
    columns = math.ceil(math.sqrt(grid_count))
    tiles = images[grid_ids.tolist()].cpu().numpy()[..., :3]
    rows = math.ceil(grid_count / columns)
    height, width = tiles.shape[1:3]
    grid = np.zeros((rows * height, columns * width, 3), dtype=tiles.dtype)
    for index, tile in enumerate(tiles):
        row, column = divmod(index, columns)
        grid[row * height : (row + 1) * height, column * width : (column + 1) * width] = tile
    files = []
    try:
        from PIL import Image

        for pick in picks:
            path = folder / f"env_{pick:05d}.png"
            Image.fromarray(images[pick].cpu().numpy()[..., :3]).save(path)
            files.append(str(path))
        path = folder / f"grid_{grid_count}_envs.png"
        Image.fromarray(grid).save(path)
        files.append(str(path))
    except ImportError:
        path = folder / f"grid_{grid_count}_envs.npy"
        np.save(path, grid)
        files.append(str(path))
    return files


# --------------------------------------------------------------------------------------------------------------------
# Parent process: run cases, judge, summarize
# --------------------------------------------------------------------------------------------------------------------


def judge(case: Case, result: dict) -> tuple[str, str]:
    """Compare the measurements with the behavior that the known issue describes.

    Returns ``PASS``, ``FAIL`` or ``SKIP`` with a one-line verdict. ``SKIP`` means the GPU ran out of
    memory, so this GPU cannot show the behavior of the case.
    """
    setting = result.get("max_envs_setting", "")
    images = result.get("images", {})
    error = result.get("error")
    valid_images = bool(images) and images["finite"] and images["num_black_envs"] == 0 and images["num_faint_envs"] == 0
    split = result.get("num_render_products", 1) > 1
    error_text = " ".join([error or "", *result.get("error_notes", [])])
    if setting == "all" and case.above_limit:
        if error and FAILED_FRAME in error_text and MAX_ENVS_ENV in error_text:
            return "PASS", "the first frame failed and the error names the environment variable"
        return "FAIL", f"expected a failed frame with a note, got: {error_text[:200]!r}"
    if error and (result.get("gpu_memory_exhausted") or "out of memory" in error_text.lower()):
        peak = result.get("peak_gpu_memory_mib")
        used = f" at {peak / 1024:.1f} GiB" if peak else ""
        return "SKIP", f"the GPU ran out of memory{used}; this case needs a GPU with more memory"
    if error:
        return "FAIL", f"unexpected error: {error_text[:300]}"
    if not valid_images:
        return "FAIL", f"invalid images: {images}"
    if setting.isdecimal():
        if split:
            return "FAIL", "a fixed group size must not start the search, but a search warning was logged"
        return "PASS", f"fixed group size {setting}: no search, all images valid"
    if case.above_limit and not split:
        return "FAIL", "expected a warning with the group size, none logged"
    if not case.above_limit and split:
        return "FAIL", f"unexpected split into {result['num_render_products']} render products"
    if case.above_limit:
        expected = expected_groups(case)
        actual = result["envs_per_render_product"]
        note = "" if actual == expected else f" (estimate {expected}; a different group size is not a failure)"
        return "PASS", f"{result['num_render_products']} render products with at most {actual} environments each{note}"
    return "PASS", "one render product, all images valid"


class GpuMemorySampler(threading.Thread):
    """Sample the used GPU memory with nvidia-smi while a case runs."""

    def __init__(self, device_index: int) -> None:
        super().__init__(daemon=True)
        self.device_index = device_index
        self.peak_mib: int | None = None
        self._stop_event = threading.Event()

    def run(self) -> None:
        command = [
            "nvidia-smi",
            f"--id={self.device_index}",
            "--query-gpu=memory.used",
            "--format=csv,noheader,nounits",
        ]
        while not self._stop_event.is_set():
            try:
                used = int(
                    subprocess.run(command, capture_output=True, text=True, timeout=10).stdout.strip().splitlines()[0]
                )
                self.peak_mib = used if self.peak_mib is None else max(self.peak_mib, used)
            except (OSError, ValueError, IndexError, subprocess.TimeoutExpired):
                return
            self._stop_event.wait(1.0)

    def stop(self) -> int | None:
        self._stop_event.set()
        self.join(timeout=15)
        return self.peak_mib


def run_child(case: Case, args: argparse.Namespace, passthrough: list[str]) -> dict:
    """Run one case in a fresh process and return its result."""
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    result_path = output_dir / f"{case.name}.json"
    log_path = output_dir / f"{case.name}.log"
    result_path.unlink(missing_ok=True)
    command = [
        sys.executable,
        __file__,
        "--_child",
        "--case",
        case.name,
        "--result_json",
        str(result_path),
        "--num_steps",
        str(args.num_steps),
        "--output_dir",
        str(output_dir),
        *(["--save_images"] if args.save_images else []),
        *passthrough,
    ]
    env = dict(os.environ)
    if args.max_envs_per_render_product is not None:
        env[MAX_ENVS_ENV] = args.max_envs_per_render_product
    device_index = int(re.sub(r"\D", "", args.device or "0") or 0)
    sampler = GpuMemorySampler(device_index)
    sampler.start()
    started = time.perf_counter()
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, env=env, timeout=args.timeout)
    peak = sampler.stop()
    if result_path.is_file():
        result = json.loads(result_path.read_text(encoding="utf-8"))
    else:
        result = {
            "case": case.name,
            "error": f"the case process exited with code {process.returncode} without a result",
        }
    result["exit_code"] = process.returncode
    result["peak_gpu_memory_mib"] = peak
    result["wall_seconds"] = round(time.perf_counter() - started, 1)
    result["log"] = str(log_path)
    result["status"], result["verdict"] = judge(case, result)
    result_path.write_text(json.dumps(result, indent=1), encoding="utf-8")
    return result


def summarize(results: list[dict], output_dir: Path) -> str:
    lines = [
        "| Case | Result | Render products | Envs per product | Peak GPU memory | Time | Verdict |",
        "|---|---|---:|---:|---:|---:|---|",
    ]
    for r in results:
        peak = f"{r['peak_gpu_memory_mib'] / 1024:.1f} GiB" if r.get("peak_gpu_memory_mib") else "-"
        lines.append(
            f"| {r['case']} | {r['status']} | {r.get('num_render_products', 1 if not r.get('error') else '-')} |"
            f" {r.get('envs_per_render_product', '-')} | {peak} | {r.get('wall_seconds', '-')} s | {r['verdict']} |"
        )
    text = "\n".join(lines)
    (output_dir / "summary.md").write_text(text + "\n", encoding="utf-8")
    return text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--list", action="store_true", help="Print the cases with their estimated buffer sizes and exit."
    )
    parser.add_argument(
        "--case", action="append", choices=[*CASES, "custom"], help="Case to run. Repeat for several cases."
    )
    parser.add_argument("--all", action="store_true", help="Run every case except custom.")
    custom = parser.add_argument_group(
        "custom case", "Sizes of --case custom. The limit check follows from the estimate."
    )
    custom.add_argument("--num_envs", type=int, default=512)
    custom.add_argument("--width", type=int, default=100)
    custom.add_argument("--height", type=int, default=100)
    custom.add_argument("--spp", type=int, default=1, help="Path-tracing samples per pixel.")
    custom.add_argument("--no_dlss", action="store_true", help="Render at the output size instead of DLSS upscaling.")
    parser.add_argument("--num_steps", type=int, default=3, help="Environment steps per case before the image check.")
    parser.add_argument("--output_dir", default="qa_render_split_results", help="Folder for results, logs and images.")
    parser.add_argument("--save_images", action="store_true", help="Save PNG tiles of a few environments per case.")
    parser.add_argument("--timeout", type=int, default=3600, help="Seconds before a case process is killed.")
    parser.add_argument(
        "--max_envs_per_render_product",
        default=None,
        help=(
            f"Optional: value of {MAX_ENVS_ENV} for the case processes (auto, all or an integer)."
            " Unset keeps the default search."
        ),
    )
    parser.add_argument("--_child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--result_json", help=argparse.SUPPRESS)
    return parser


def main() -> int:
    parser = build_parser()
    if "--_child" in sys.argv:
        from isaaclab.app import add_launcher_args
        from isaaclab_tasks.utils import setup_preset_cli

        add_launcher_args(parser)
        parser.set_defaults(device=None)
        args, hydra_args = setup_preset_cli(parser)
        case = custom_case(args) if args.case[0] == "custom" else CASES[args.case[0]]
        result = run_case(case, args, hydra_args)
        Path(args.result_json).write_text(json.dumps(result, indent=1), encoding="utf-8")
        print(json.dumps(result, indent=1))
        return 0

    args, passthrough = parser.parse_known_args()
    if args.list:
        list_cases()
        return 0
    names = list(CASES) if args.all else (args.case or [])
    if not names:
        parser.error("select cases with --case NAME or --all, or print them with --list")
    cases = {name: (custom_case(args) if name == "custom" else CASES[name]) for name in names}
    custom_args = [
        "--num_envs",
        str(args.num_envs),
        "--width",
        str(args.width),
        "--height",
        str(args.height),
        "--spp",
        str(args.spp),
        *(["--no_dlss"] if args.no_dlss else []),
    ]
    # Keep the documented backend selection unless the command line names its own.
    for override in DEFAULT_OVERRIDES:
        key = override.split("=", 1)[0]
        if not any(token.startswith(key + "=") for token in passthrough):
            passthrough.append(override)
    device = next((passthrough[i + 1] for i, t in enumerate(passthrough[:-1]) if t == "--device"), None)
    device = device or next((t.split("=", 1)[1] for t in passthrough if t.startswith("--device=")), None)
    args.device = device
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    print(f"Isaac Lab QA: OVRTX render product split. Cases: {', '.join(names)}. Overrides: {' '.join(passthrough)}")
    results = []
    for name, case in cases.items():
        e = estimate(case)
        print(
            f"\n== {name}: {case.summary} ({case.num_envs} environments of {case.width}x{case.height},"
            f" {case.spp} spp, tiled image {e['image']},"
            f" estimated buffers {e['pixel_buffer_gib']:.2f} and {e['sample_buffer_gib']:.2f} GiB)",
            flush=True,
        )
        result = run_child(case, args, passthrough + (custom_args if name == "custom" else []))
        results.append(result)
        print(
            f"   {result['status']}: {result['verdict']} ({result['wall_seconds']} s, log {result['log']})", flush=True
        )
        for line in result.get("ovrtx_log_lines", [])[:3]:
            print(f"   renderer log: {line[:200]}")
    print("\n" + summarize(results, output_dir))
    return 1 if any(r["status"] == "FAIL" for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())

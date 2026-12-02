# QA: OVRTX render product split (Isaac Lab 3.1)

## What is tested

A camera sensor of the OVRTX renderer renders the images of all environments into one tiled image. The renderer
keeps several buffers of that image on the GPU. One buffer may not grow to 4 GiB or more. Above that limit the
renderer fails the frame. Isaac Lab 3.1 then renders the camera sensor in smaller groups of environments. Each
group is one "render product" of the renderer. A warning names the group size.

The Isaac Lab documentation describes this behavior in the known issue "Large RTX camera workloads can return black
or corrupted images" (`docs/source/refs/issues.rst`).

Three things make the tiled image large: many environments, large camera images, and path-tracing samples per
pixel (SPP). The script `qa_render_split.py` has one case for each, plus a baseline that stays below the limit.
It uses only public Isaac Lab configuration:

- the task `Isaac-Cartpole-Camera`, selected with the documented command line `physics=newton_mjwarp renderer=ovrtx`,
- `env_cfg.scene.num_envs`,
- `env_cfg.scene.tiled_camera.width` and `height`,
- `env_cfg.scene.tiled_camera.render_settings = {"omni:rtx:rtpt:spp": ("Int", N)}`, the documented per-camera
  render setting field of `CameraCfg` with the OVRTX setting for path-tracing samples per pixel,
- `OVRTXRendererCfg.log_file_path`, so that each case keeps its own renderer log.

The script does not touch renderer internals. It reads the camera images through `scene["tiled_camera"].data.output`
and the warnings through the standard Python `logging` module.

## Requirements

- Isaac Lab 3.1 checked out and set up with `uv`, with the `ovrtx` extra. Linux x86-64 or Windows 11 x64. The
  `ovrtx` wheel exists for both. The script was run on Linux only.
- An NVIDIA RTX GPU with at least 24 GB of memory for the baseline and the SPP case. The two pixel cases need far
  more, see "GPU memory" below. On a smaller GPU they end as SKIP, not as FAIL.
- A driver version from the Isaac Lab installation page.
- `nvidia-smi` on the `PATH` for the GPU memory column. Without it, the column stays empty.

## How to run

Run from the Isaac Lab repository root. The same commands work on Linux and Windows.

```
uv run --extra ovrtx python <path>/qa_render_split.py --list
uv run --extra ovrtx python <path>/qa_render_split.py --all --save_images
uv run --extra ovrtx python <path>/qa_render_split.py --case many-spp
uv run --extra ovrtx python <path>/qa_render_split.py --case custom --num_envs 1024 --width 132 --height 132 --spp 1
```

Options:

- `--case NAME` runs one case. Repeat it for several cases. `--all` runs every case except `custom`.
- `--case custom` takes its sizes from `--num_envs`, `--width`, `--height`, `--spp` and `--no_dlss`. Use it to
  probe a GPU with other sizes.
- `--save_images` writes PNG files of three environments and a grid of up to 64 environments per case.
- `--output_dir DIR` sets the result folder (default `qa_render_split_results`).
- `--num_steps N` sets the environment steps before the image check (default 3).
- `--device cuda:N` and the other Isaac Lab launcher options pass through to the case processes.
- Hydra overrides pass through as well. `physics=...` or `renderer=...` on the command line replace the defaults.

The first case of a session compiles renderer shaders. Expect a minute before its first frame.

Each case runs in its own process. The script prints one PASS, FAIL or SKIP line per case and writes `summary.md`,
one `<case>.json` with the measurements, one `<case>.log` with the console output and one `<case>.ovrtx.log` with
the renderer log to the output folder. The exit code is 0 when no case failed. SKIP means that the GPU ran out of
memory, so this GPU cannot show the behavior of the case.

## The cases

`--list` prints this table with the estimates that the script computes.

| Case | Environments | Image | SPP | Tiled image | Largest buffer | Expected |
|---|---:|---:|---:|---:|---:|---|
| baseline | 512 | 100x100 | 1 | 2300x2300 | 0.08 GiB | one render product, no warning |
| many-spp | 512 | 128x128 | 100 | 2944x2944 | 5.65 GiB | warning, 2 render products of 256 environments |
| many-envs | 12288 | 150x150 | 1 | 16650x16650 | 4.13 GiB | warning, 2 render products of 6144 environments |
| large-resolution | 144 | 1400x1400 | 1 | 16800x16800 | 4.21 GiB | warning, 2 render products of 72 environments |

How the estimate works: the tiled image has `ceil(sqrt(N))` columns of tiles. The renderer upscales with DLSS, so it
renders a large tiled image at half the output size along each axis. The largest per-pixel buffer takes 64 bytes
per rendered pixel. The sample buffer takes 28 bytes per rendered pixel and sample. A buffer of 2^32 bytes or more
fails the frame. The search halves the number of environments per render product until the buffers fit.

The group size in the table is an estimate. A different group size is not a failure, as long as a warning names a
group smaller than the number of environments and every environment has a valid image. Small tiled images render
at a larger internal scale, so a half-size image can still fail and the search halves again.

## What a case checks

- **No error.** Environment creation, reset and the steps raise nothing.
- **The warning.** Above the limit, a warning of the form "The camera now uses N render products with at most M
  environments each" is logged. Below the limit, no such warning appears.
- **Valid images.** After the steps, the RGB image of every environment is finite and shows the scene: no
  environment is black, and each has at least 0.2 percent lit pixels and a maximum of at least 16. The JSON result
  also counts environments at a quarter or four times the median brightness, for information only. The cart moves,
  so the brightness of a cartpole image varies between environments.
- **Renderer log.** The case prints the lines of its renderer log that name the limit, for example
  "Path Tracing sample buffer needs 5346936000 bytes ... above the device storage-buffer limit of 4294967295 bytes".

## Command-line checks without the script

The documented Isaac Lab commands reproduce the same cases. The split warning appears in the console as a
`[WARNING]` line of the form "The first frame failed while camera ... rendered all 512 environments in one render
product. ... The camera now uses 2 render products with at most 256 environments each." The commands below run from
the Isaac Lab repository root.

The first frame fails on purpose in the cases with a warning. The renderer reports that failure with `[Error]` lines
from `omni.rtx` before the warning, for example "Path Tracing sample buffer needs 6066995200 bytes ... above the
device storage-buffer limit of 4294967295 bytes" and "Renderer failed to return results for a partition of 1
products". These lines are expected. They are a failure only when no warning follows them.

The per-camera render setting needs a list of a type name and a value. Write it with double quotes around the whole
override and single quotes around the type name:

```
"env.scene.tiled_camera.render_settings.omni:rtx:rtpt:spp=['Int',100]"
```

This form reaches Isaac Lab unchanged in `bash`, Git Bash, the Windows command prompt (`cmd.exe`), Windows
PowerShell 5.1 and PowerShell 7. Do not use the opposite quotes (single quotes outside, double quotes inside). The
command prompt keeps the outer single quotes and removes the inner double quotes, so Hydra stops with
`LexerNoViableAltException`. Windows PowerShell 5.1 removes the inner double quotes as well. Isaac Lab then receives
the text `[Int,100]` instead of a list, and the run stops at the camera start with
`ValueError: too many values to unpack (expected 2)`.

On Windows:

- Write each command on one line. Remove the `\` at the line ends and join the lines.
- Set the environment variable of cases 4, 5 and 7 before the command, and remove it after the command. Otherwise
  it stays set for the next checks. The examples set the value `all` of case 4. Cases 5 and 7 use `256`.
  - Command prompt: `set ISAAC_LAB_OVRTX_MAX_ENVS_PER_RENDER_PRODUCT=all`, then the command, then
    `set ISAAC_LAB_OVRTX_MAX_ENVS_PER_RENDER_PRODUCT=`.
  - PowerShell: `$env:ISAAC_LAB_OVRTX_MAX_ENVS_PER_RENDER_PRODUCT="all"`, then the command, then
    `Remove-Item Env:ISAAC_LAB_OVRTX_MAX_ENVS_PER_RENDER_PRODUCT`.

The commands were run on Linux with `bash`. Case 2 ran with the quotes above. The other cases ran with the older
form `'...spp=["Int",100]'`, which gives Isaac Lab the same value in `bash`. The Windows behavior of the quotes comes
from the argument rules of the command prompt, PowerShell and the C runtime. It was not run on Windows.

1. **Baseline, no split expected.** Verified.

   ```
   uv run --extra ovrtx isaaclab random_agent --task Isaac-Cartpole-Camera --num_envs 512 --max_steps 20 \
       physics=newton_mjwarp renderer=ovrtx
   ```

   Expected: the random agent runs, no "render products" warning.

2. **Samples per pixel, automatic split.** Expected: the `[Error]` lines of the failed first frame, then the
   warning with 2 render products of 256 environments, then the random agent runs and exits with code 0.
   Verified.

   ```
   uv run --extra ovrtx isaaclab random_agent --task Isaac-Cartpole-Camera --num_envs 512 --max_steps 20 \
       physics=newton_mjwarp renderer=ovrtx \
       env.scene.tiled_camera.width=128 env.scene.tiled_camera.height=128 \
       "env.scene.tiled_camera.render_settings.omni:rtx:rtpt:spp=['Int',100]"
   ```

3. **The same during training.** Verified with 3 iterations: the warning appears before the first iteration, and
   training continues. Add `--viz newton_gl` to watch the scene. The viewer was not tested with this command.

   ```
   uv run --extra ovrtx isaaclab train --rl_library rsl_rl --task Isaac-Cartpole-Camera --num_envs 512 \
       --max_iterations 3 physics=newton_mjwarp renderer=ovrtx \
       env.scene.tiled_camera.width=128 env.scene.tiled_camera.height=128 \
       "env.scene.tiled_camera.render_settings.omni:rtx:rtpt:spp=['Int',100]"
   ```

4. **Samples per pixel, search disabled.** This case checks the error, not a working run. The value `all` keeps
   all 512 environments in one render product, so the first frame must fail. Expected: the `[Error]` lines of the
   failed frame, then `RuntimeError: Operation 'step(dt=0.0)' failed`, followed by the note "One cause of a failed
   frame is a camera sensor with too many environments ..." and the line that names the environment variable.
   Exit code 1. Verified.

   ```
   ISAAC_LAB_OVRTX_MAX_ENVS_PER_RENDER_PRODUCT=all uv run --extra ovrtx isaaclab random_agent \
       --task Isaac-Cartpole-Camera --num_envs 512 --max_steps 20 physics=newton_mjwarp renderer=ovrtx \
       env.scene.tiled_camera.width=128 env.scene.tiled_camera.height=128 \
       "env.scene.tiled_camera.render_settings.omni:rtx:rtpt:spp=['Int',100]"
   ```

5. **Samples per pixel, fixed group size.** Same command as 4 with the value `256`. Verified: no warning, the
   agent runs.

6. **Many environments or large images.** Needs a GPU well above 80 GB, see "GPU memory". Expected there: the
   warning with 6144 or 72 environments per render product. Verified on a 48 GB GPU that both commands fail
   with `NGX CreateFeature failed` and `ERROR_OUT_OF_DEVICE_MEMORY` in the console, exit code 1. Not verified
   above 48 GB.

   ```
   uv run --extra ovrtx isaaclab random_agent --task Isaac-Cartpole-Camera --num_envs 12288 --max_steps 20 \
       physics=newton_mjwarp renderer=ovrtx env.scene.tiled_camera.width=150 env.scene.tiled_camera.height=150
   uv run --extra ovrtx isaaclab random_agent --task Isaac-Cartpole-Camera --num_envs 144 --max_steps 20 \
       physics=newton_mjwarp renderer=ovrtx env.scene.tiled_camera.width=1400 env.scene.tiled_camera.height=1400
   ```

7. **Step time with and without the search.** The documented benchmark command with the overrides of case 2, once
   as is and once with `ISAAC_LAB_OVRTX_MAX_ENVS_PER_RENDER_PRODUCT=256`. The second run skips the failed first
   frame. Verified: both runs end with the same layout and about the same throughput, 4118 and 4175 steps per
   second, and the startup step took 1.35 s with the search and 1.07 s without it.

   ```
   uv run --extra ovrtx isaaclab benchmark runtime --task Isaac-Cartpole-Camera --num_envs 512 \
       --warmup_steps 10 --num_steps 50 physics=newton_mjwarp renderer=ovrtx \
       env.scene.tiled_camera.width=128 env.scene.tiled_camera.height=128 \
       "env.scene.tiled_camera.render_settings.omni:rtx:rtpt:spp=['Int',100]"
   ```

8. **Look at the camera images.** The tutorial script of the tiled camera panel accepts the same overrides and
   shows the images of 12 environments in the Newton viewer. Needs a display. Verified under a virtual X display:
   the console shows the split warning, and the viewer shows the camera images of 12 environments with the camera
   source "Camera (RGB sensor)". The script runs until you close the window.

   ![Newton viewer with the tiled camera panel](images/visualizer-tiled-camera-panel.png)

   ```
   uv run --extra ovrtx python scripts/tutorials/07_visualizers/run_tiled_camera_visualizer.py \
       --task Isaac-Cartpole-Camera --num_envs 512 --viz newton physics=newton_mjwarp renderer=ovrtx \
       env.scene.tiled_camera.width=128 env.scene.tiled_camera.height=128 \
       "env.scene.tiled_camera.render_settings.omni:rtx:rtpt:spp=['Int',100]"
   ```

The commands show the warning and the error, but not the content of every environment image. The script adds
that check.

## Optional: the environment variable

The warning names `ISAAC_LAB_OVRTX_MAX_ENVS_PER_RENDER_PRODUCT`. It is not part of the documented interface, so
these checks are optional. The option `--max_envs_per_render_product VALUE` sets the variable for the case processes:

- `--max_envs_per_render_product all` with a case above the limit: the first frame fails, the run stops with an
  error, and the error names the variable. The script expects this and reports PASS.
- `--max_envs_per_render_product 256` with `--case many-spp`: no search, no warning, valid images.

## GPU memory

The renderer needs a lot of GPU memory per rendered pixel. Measured with one render product, 1 SPP, DLSS off
(rendered size equals output size), search off:

| Rendered pixels | Peak GPU memory of the process |
|---:|---:|
| 17.8 million (4224x4224) | 18.9 GiB |
| 36.1 million (6072x5940) | 35.5 GiB |

That is about 0.9 KiB per rendered pixel. DLSS adds at least 70 bytes per output pixel on top: the same 36.1 million
rendered pixels with a 12144x11880 output ran out of memory at 45.7 GiB. The pixel limit of
the 64-byte buffer lies at 67 million rendered pixels, so a frame at that limit needs about 60 GB of GPU memory
before the split. The search then keeps the failed try in the scene (about 10 GB, measured with the search
disabled) and renders the two halves, which need about the same total as the whole. The two pixel cases therefore
need a GPU well above 80 GB. This was not verified. On a 48 GB GPU they end as SKIP after the renderer reports
`ERROR_OUT_OF_DEVICE_MEMORY` or `NGX CreateFeature failed`. A fixed group size does not help there, because two
half-size render products need the same total memory. DLSS off does not help either, because the limit counts
rendered pixels.

The SPP case is the one that fits on common GPUs. Its sample buffer grows with the samples per pixel while the other
buffers stay small.

## Measured on the reference machine

Linux, NVIDIA RTX PRO 5000 Blackwell (48 GB), driver 595.80, Isaac Lab `release/3.1.0` at commit `8cec147f4`,
ovrtx 0.7.0.1794596436, `physics=newton_mjwarp renderer=ovrtx`, 3 steps per case. Times include the start of the
process and the shader compilation. The peak is the used memory of the whole GPU as `nvidia-smi` reports it.

`--all`:

| Case | Result | Render products | Envs per product | Peak GPU memory | Time | Verdict |
|---|---|---:|---:|---:|---:|---|
| baseline | PASS | 1 | - | 4.9 GiB | 24 s | one render product, all images valid |
| many-spp | PASS | 2 | 256 | 13.1 GiB | 30 s | 2 render products with at most 256 environments each |
| many-envs | SKIP | - | - | 47.3 GiB | 37 s | the GPU ran out of memory; this case needs a GPU with more memory |
| large-resolution | SKIP | - | - | 47.2 GiB | 23 s | the GPU ran out of memory; this case needs a GPU with more memory |

The renderer log of `many-spp` names the limit: "Path Tracing sample buffer needs 6066995200 bytes (2166784 pixels
per launch, 100 samples per pixel, 28 bytes per sample) for the 1472 x 1472 view, above the device storage-buffer
limit of 4294967295 bytes". The warning of Isaac Lab then says that the camera uses 2 render products with at most
256 environments each.

Optional checks with the environment variable:

| Command | Result | Peak GPU memory | Time | Verdict |
|---|---|---:|---:|---|
| `--case many-spp --max_envs_per_render_product all` | PASS | 8.7 GiB | 21 s | the first frame failed and the error names the environment variable |
| `--case many-spp --max_envs_per_render_product 256` | PASS | 8.4 GiB | 30 s | fixed group size 256: no search, all images valid |
| `--case many-envs --max_envs_per_render_product 6144` | SKIP | 41.7 GiB | 34 s | out of memory with two render products of 6144 environments |

The difference between 13.1 GiB (search) and 8.4 GiB (fixed group) is the failed first try, which stays in the
scene. The script samples the GPU memory once per second, so a short peak can be missed.

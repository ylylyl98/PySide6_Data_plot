# Megasweep

[Project home](../../README.md) · [简体中文](../zh-CN/megasweep.md)

Megasweep is a native Qt Quick workspace for two-coordinate optical sweeps and
scalar transport measurements. Open **Megasweep** in the workflow rail, then
choose **PL**, **Reflection**, or **Transport**. Each mode retains its own source,
backgrounds, parameters and display settings.

## Select data

Use the application's **Folder…** and **File…** actions, or **Open file…** in the
workspace. The shared source picker supports search, optical/transport candidate
filters and external files. **Optical** lists spectral scans whose points move two
coordinates independently. This is judged from the column names and a few rows of
each table, so renamed scans are found as well. Single gate sweeps, reference
spectra, `_pairs` tables and the generated `Processed Data/` and `*_outputs/`
directories are left out. The tables of several detectors stand together, and each
names the others under **Same scan**. Tables that did not change are not opened again.

By default, the picker lists compatible files in the whole experiment folder,
which can be a sample folder or any folder above it, and reveals its selected file. PL, Reflection and Transport separately
remember their browsing folder, last file and search scope across restarts.
Remembered files are not automatically loaded or analyzed. Reopening clears old
search text so it cannot hide the selected file.

| Search scope | Files shown |
| --- | --- |
| Current folder | CSVs in the browsing folder |
| Include subfolders | The browsing folder and its subfolders |
| Entire experiment (default) | The experiment root and its subfolders |

Choosing a new Folder prioritizes that folder without clearing loaded data.
Selecting a file moves the next File picker to its parent directory. For an
external file outside the current experiment, that parent becomes the new
experiment root.

Changing the browsing folder does not move a loaded measurement's output folder.
Switching modes or workflows does not replace another mode's selected CSV.
Use Reload after acquisition changes a file. Parameter changes operate on the
loaded snapshot rather than continuously rereading a growing CSV.

Optical CSVs have two sweep-coordinate columns and numeric wavelength headers in
nm. Transport CSVs have scalar numeric columns; supported unit rows and acquisition
metadata are retained. Select the scan axes and signal channel explicitly when
the available columns are ambiguous.

## Analyze

- **PL:** integrated intensity with automatic or manual baseline, peak energy,
  original or transformed doping/electric-field coordinates, and available bias
  current/resistance maps.
- **Reflection:** background-normalized spectra, peak-to-peak, fixed-energy and
  peak-position maps. The reference preview compares the raw signal, selected
  background and normalized spectrum at a measured coordinate.
- **Transport:** a scalar map, one-dimensional curve or fixed-coordinate cut,
  with available scan-direction and pass filters.
- **Spectral slices:** choose the axis to hold fixed and a measured value,
  in numbers or on the map; step through the values and optionally calculate the
  second derivative on the measured energy grid. One export writes
  every cut along both axes.

Reflection peak-to-peak and peak-position maps start with **Auto Energy Window**
enabled and use the full measured energy range. Editing either bound saves a
manual window for that scan. Enable Auto Energy Window to restore the full range.
PL retains its original initial window, or starts with all energies if the scan has none of it. Automatic background scaling uses separate
reference windows that must contain usable measured channels.

### Automatic colors and isolated spikes

**Color → Auto** uses the 2nd and 98th percentiles for maps with at least
50 finite values. Smaller maps and tied percentiles use the extrema. Spectral
slices use the 0.5th and 99.5th percentiles. Maps, slices and both global and
per-frame movie scales limit the influence of sparse extremes separated from
the main distribution by a large gap. This helps preserve contrast when a
cosmic ray causes a spike. The original measurements and CSV values still
include the spike, which may appear saturated. The distribution alone cannot
identify its origin. Turn off **Auto** and widen the limits to inspect isolated peaks.

### Reflection workflow

1. Use **Open scan…** below the mode tabs in the left sidebar. Check the resolved X and Y columns, then use **Background** to select a reference with matching wavelength channels.
2. In **Analysis map**, select **Map quantity** to switch between peak-to-peak RC, RC at one energy, peak position or an available electrical signal. **RC peak-to-peak + position** shows both maps side by side, or one above the other in a narrow window. They share the energy window, the coordinates and the zoom, and each has its own colors. One save writes both. Beside a spectral cut both maps show the line, and their values along it are drawn as two curves. The automatic target for fixed-energy RC is the measured channel nearest the midpoint of the energy range. Edit it to use a specific energy. **Plot limits** above the plot groups the X, Y and color bounds. Type a bound and press Enter or leave the field to update that range. Each axis direction button immediately reverses that axis. Choose **RdBu_r** (default) or **RdBu** in the Color group. Turning on **Color → Auto** updates the color scale immediately.
3. In **Reference spectra**, type an X or Y coordinate and press Enter or leave the field. The preview selects the nearest measured value on that axis, then the closest available value on the other axis. Both fields show the selected scan point. Use Repeat for duplicate measurements. The RC plot marks the selected measurement. Selecting a matching background opens this preview automatically. Each peak of the scan has one thin vertical line, at its energy in the spectrum shown, and the line moves with the point. Dark lines are certain. Light dashed lines are doubtful, or the peak was not found at this point; the line then stays at the energy where the peak is strongest. In scans with many points per doping, a clear peak that hardly changes with the gates is doubtful, too. Evenly spaced ripples and features of the background get no line. A peak that jumps at some doping still has one line. The line is at the top or at the dip beside it, whichever leaves the background more over the whole scan. Points where the peak is strong count more. The background is the straight line between points 8 meV outside of both. If they differ by less than 20 %, the sharper one is used, or in scans with many points per doping the top of a strong peak and the dip of a weak one. If one of them changes to the other side during the scan, the other one is used. A dip is labeled, for example `1.861 eV dip`. Click a line to fill in the energy window for that peak: it holds the peak at every scan point where it was found, and stops before the next peak. The peak position map then follows this peak. The energies at both edges are written beside them. Zoom or pan along the energy to see a weak peak: the heights follow the visible part, and **Home** shows everything again. Drag an edge of the shaded window or type a bound to change it. Each peak remembers its own window, so another peak and back restores it. Click the line of the current peak again for the recommended window. **Peak marks** hides the lines. New scans use the measured background at scale 1. Under **Background → Normalization**, turn on **Auto Background Scale** to estimate one multiplier for the entire scan. **Auto-select scale windows** selects stable intervals of the calibration spectrum/background ratio from the current file and displays their energy bounds. Review them for broad features. Turn off automatic window selection to edit the intervals under **Advanced reference settings**. Reopening a scan restores its saved settings.
4. In **Spectral cut**, choose under **Fixed value** which axis of the map beside it to hold fixed, for example BG or TG. Click the map beside the cut, or drag its green line, to choose the value. The number follows the line, and the frame of the cut has the same color. A new axis or value is drawn at once, also when **Auto Update** is off. The value starts at the measured value nearest to 0. Type any number and press Enter to go to the nearest measured value, or use the arrows, the Up and Down keys or the mouse wheel to go to the next one. For doping and E-field, values with few points are skipped. **Matching points** holds the tolerance, the minimum number of points and, for doping and E-field, the exact coordinates. While it is closed, its heading names every setting that differs from the default. Under the cut stands the RC spectrum of one point, or its second derivative if the cut shows it. Click the map or the cut, or type a coordinate, to choose the nearest measured point. The peak lines and the energy window are those of **Reference spectra** and work the same way. **Map quantity** changes the map beside the cut. The curves of the shown maps along the cut stand right beside it, and the color scale with its fields under them. In a window with enough height, the distribution of the shown values stands on the scale. Drag its two lines to change **Min** and **Max**. **Spectrum** folds the spectrum away, which leaves its room to the cut. The fields of the colors then stand above the plot. The map and the spectrum are not part of the saved figure. The title states the sample, point, fixed value, ratio, detector and background, and the temperature and field when they are recorded. Files are named by the fixed value, for example `fixed_BG_-2.000V_DRR.png`, with `D2E` for the second derivative.

5. **Export all slices** exports every cut along both axes. The number of cuts and the estimated size stand beside the button. Each axis gets a folder, for example `fixed_doping_DRR_P`, with a PNG and a CSV for each cut, one MP4, the table of contents `index.csv` and `settings.json`. With **Same color scale** on, all pictures and the video share one scale. With it off, each cut has its own, and the folder name adds `_own`. Typed color limits take precedence. The vertical axis of all pictures and the video is always the range of all cuts, whatever **Y** says on the page. `view` in `settings.json` states it. The same settings use their folder again and add only what is missing. Other settings get a new folder, `_002`. The page shows the count and can be cancelled. A cancelled folder keeps its finished files, its `settings.json` says `incomplete`, `index.csv` lists only the finished cuts, and the same export adds the rest without repeating them. Only the video is made anew. No report, upload or automatic export counts the folder as a result before that.

A BG–TG scan has **Coordinates** above **Fixed value** in the left sidebar: **BG–TG** and **Doping–E-field**. One click changes the map, the axes of the cut, the fields of the point and the export together. The cut is converted through the chosen point, to the nearest measured value. If no record states the ratio r, its field stands under the buttons. Click **Doping–E-field** and type r, and the change follows. Other scans, such as Doping–Vbias, use their own two axes and units and have no buttons.

The vertical axis of a cut starts with the range that all cuts of the scan along this axis take together. It stays the same from cut to cut, and places without data stay empty. **Y → Auto** gives each cut its own range, and **Min** and **Max** can be typed. Both change only what the page shows. Another scan, other coordinates or another fixed axis start with the range of all cuts again. **X → Auto** is the energy range in which this table has values. Channels that are empty, or 0 in every spectrum, do not count.

The PL maps of intensity and peak energy also start with the vertical range of the whole map, on the page and in their files. A typed **Min** and **Max**, or a zoomed range, belongs to that map and is saved with it.

**Gate coordinates** assigns TG and BG from the selected column names. If both names are ambiguous, scans that already used a gate transform show **Top gate (TG)**. Select one paired definition under **Doping (D) and E-field (E)**: either D = TG + r × BG and E = TG − r × BG, or D = r × TG + BG and E = r × TG − BG. Both equations use the same lever-arm ratio r. The same choice applies to maps and spectral cuts.

**PL:** A scan opens with the map, the cut and the spectrum of one point together. Click the map, and the cut and the spectrum follow. Click the cut to choose another point of it. The value of the cut and the point can also be typed or stepped, and go to the nearest measured value, as in Reflection. **Map quantity** above the plot chooses the map. The colors are those of the PL page, and **Log** beside the color scale gives counts logarithmic colors. Zero and negative counts are gray there. **Spectra** shows the spectrum of one point alone with the highest values of the scan. Lines mark the energies of the peaks in this spectrum, light dashed lines those that are doubtful or that only other points have. They do not change the energy range. Type a range in the two **Energy** fields to see **Total PL**, the sum of the counts in this range, and the peak energy side by side. One save writes both, and their titles and file names state the range, for example `pl_intensity_1.62-1.66eV` and `peak_energy_1.62-1.66eV`. The peak energy is a true local maximum within the range. It stays empty where the spectrum is highest at an end of the range, or where the top is less than 5 times the noise above its sides. Cosmic rays are removed first, and a filter wider than the peaks is shortened. The next scan of the same sample and detector starts with the range typed last. A scan without a laser wavelength but with a matching reflection background gets a hint that it may be reflection. Nothing changes by itself.

**PL background:** One dark spectrum is subtracted from every spectrum of a PL scan. It is the median of the darkest 5 % of the spectra in each channel, at least 20, without what is smooth in it above its lowest level. This removes the fixed pattern of the detector and keeps emission that is broad. A narrow line that even the darkest spectra have in common cannot be told from this pattern and is removed, too. The page, all exports and the reports show the same counts, and negative counts are kept. The CSV of a map or cut holds the measured counts as well: a cut has them in its usual columns and the others in `background_subtracted_…` behind them, a map has `raw_counts` and `background_counts`. The dark spectrum is saved beside the results as `pl_background_….csv`. A scan with fewer than 32 channels, or with several detectors or exposure times in one table, stays as measured, and the page says why. With fewer than 20 complete spectra the background has low confidence. A typed **Baseline** is used instead of it. Saved sessions and figures of earlier versions keep their counts until **Update** is pressed.

**PL Auto Save** also handles PL gate maps. When a scan has finished, all its slices are saved as with **Export all slices**, together with one BG–TG map of the intensity over all channels, `pl_intensity_full_spectrum`. Maps of one peak wait for your energy range. Reflection scans are not saved automatically. A scan that is being measured only waits. Saving starts about a minute after its record says that it is complete, once for each detector. The results go to `Processed Data` of the sample, also if the scan was opened in its `megasweep` folder. Another sample or a new start of DPTK loses nothing: in the samples opened recently on this PC, scans that finished in the last 7 days, and after the switch was turned on, are still saved. Existing results are never replaced, and deleted ones do not come back. The log states the start, the end and the reason of a failure.

**Peak-to-peak** offers two methods. **Fixed range** (default) subtracts the lowest from the highest point in the energy window. **Tracked peak** measures only the peak that is followed. For a strong peak this is RC at the peak minus RC at its valley. A weak peak is smoothed first, and a straight line between points 8 meV outside of peak and valley is taken off. Its title says `linear baseline`. **Rc Feature → Tracked peak** uses the same search for the position. After a peak was followed, **Peak** and **Dip** in **Rc Feature** show its top or its dip without a new search, and the title says which. Peak-to-peak does not depend on this. The CSV of a followed position holds `peak_energy_ev` and `dip_energy_ev` for every point where the peak was found, also outside the energy window, and `shown` names the one in the picture. Points where the peak is not found, or is outside the energy window, stay empty and light grey. If the peak is missing in the whole window, the map says so. No other peak takes its place. Following a jump needs the ratio r. Without it only neighboring points are compared, and a peak that jumps gets several lines.

Inside the per-scan folder, filenames use the analysis quantity, and its energy setting, for example `rc_at_1.65eV.csv` or `rc_p2p_1.6-1.7eV.png`. Map titles show the same setting. Peak-position exports also identify the peak, dip, automatic or tracked selection. Tracked results are saved as `rc_p2p_tracked_…` and `rc_position_tracked_…`, for a dip `rc_position_tracked_dip_…`. Identical CSV, PNG and JSON exports reuse the existing files. Changed results add a suffix such as `_002`. The matching JSON records the full source path.

In Reflection mode, **Gate coordinates → Save BG–TG and D–E maps** is on by default, so one save writes both maps. The BG–TG map keeps its usual filename and the doping–electric-field map adds `_D-E`, for example `rc_at_1.65eV_D-E.png`. The ratio r comes from the acquisition record of the scan. Without one, it comes from the doping and E-field columns, another scan of the same sample or a doping or E-field sweep, and the field's tooltip names the source. A typed value takes precedence. If nothing states the ratio, the field stays empty. Type r first, or only the BG–TG map is saved. Turn the option off to save only the displayed map.

## Reflection backgrounds

Reflection uses the same background file browser components as DRR, with a
separate selection. Open **Background references** to choose CSV files from the
current browsing folder and its subfolders, excluding analysis output folders.
Use **Browse files…** to add references from elsewhere. Files are sorted
by fit and time as in DRR; differing files name the difference and can still be chosen. Selection changes apply to
the current measurement. Choose **Custom, P, N or BN** in the background window.
Each role retains its own files and browsing location. Only the current role's
references are used, as a shared reference for every sweep point; other roles
are not pooled into the calculation. Switching measurements restores that file's
role groups. Changing Folder does not move a remembered role browsing location.

Explicit Pback/Nback/BNbackground filename labels filter candidates and detect
role conflicts. Unlabelled files may be assigned manually, subject to spectral
channel validation. Custom rejects a pool containing multiple explicitly named
roles. Legacy single-pool selections are retained under Custom without guessing
roles; mixed labelled references must be regrouped before calculation.
Its numerical background processing follows Megasweep:

| Setting | Meaning |
| --- | --- |
| All frames equally (default) | Average all selected frames across the selected files |
| First / last frame | Average the selected first / last frame from each file |
| Files equally | Average within each file, then give each file equal weight |

The first and last settings retain their original Megasweep meanings. All-frames
and equal-file averaging differ when files contain different numbers of frames.
Spectral channels must match before a background is applied. The browser's filename
classification does not certify numerical compatibility.

P+N reconstruction is not performed. DRR-specific fitted backgrounds and BN calibration are not
implicitly applied to Megasweep measurements by sharing the browser.

## Exports and movies

Use **Save CSV + PNG** in the upper right or press **Ctrl+Shift+S** to export the current result.
Megasweep exports a 432-pixel-wide PNG at 96 DPI by default. Drag it onto a blank widescreen DeckCraft slide for a 4.5-inch picture with a 3 × 2.25 inch plotting area. The colorbar sits 0.05 inches from the right edge of the plot. When editing an existing slide picture, DeckCraft keeps its current size.

New analyses write below `Processed Data/Megasweep/<source-stem>/` in the source's
bound experiment folder. Imported custom output directories remain part of their
analysis recipe. Review the actual output paths reported after exporting.
PNG uses the selected display limits and color scale; CSV retains the numerical
data. A JSON sidecar records processing and source/background provenance.
Saving the same CSV, PNG and JSON reuses the existing files. A changed export gets a new version.

In a connected DeckCraft presentation, double-click a Megasweep picture to reopen the original scan with its saved background and analysis settings. After editing, use the upper-right save action to publish the revised figure and replace the selected picture. Press **Ctrl+S** in DeckCraft to save the presentation. Keep the PNG, CSV and JSON together in the experiment's Megasweep export folder, with the original measurement files available.

The movie of all slices is part of **Export all slices**. FFmpeg is provided by `imageio-ffmpeg` and included in
the application packaging configuration. Cancelling keeps completed files.

## Saved settings and development

Native Megasweep recipes are stored separately from original Megasweep sessions.
On loading a source, compatible original per-CSV recipes may be imported without
modifying the original session files. Files and modes have distinct identities;
missing references must be resolved before Reflection can recalculate.
Legacy multiple-view layouts and line-cut tables are not fully restored. Import
notices in the log identify omitted settings; review the current recipe and
regenerate the plots.

The numerical implementation originates from
[`ylylyl98/Megasweep_data_analysis` at `2612f6f`](https://github.com/ylylyl98/Megasweep_data_analysis/tree/2612f6f9c1a0946ab62c9d9b7c221bdcb8f101ff).
It is namespaced under `core.megasweep`; native bridges and QML live alongside the
other Quick workspaces. No standalone Widgets window is created.

```powershell
.venv\Scripts\python.exe run_quick.py --workflow megasweep
.venv\Scripts\python.exe run_quick.py --workflow megasweep --megasweep-mode Transport --open "transport.csv"
.venv\Scripts\python.exe scripts\check_megasweep_integration.py
```

The integration check generates synthetic files and isolated settings, exercises
three modes and exports, and writes screenshots/reporting beneath `build/megasweep/`.
It does not operate on experimental source files.

`check_megasweep_scan.py` walks through the page with a real scan, without a window: peak marks, ranges, maps in both
coordinates, slices and **Export all slices**, or the PL background, intensity, peak energy and automatic saving.

```powershell
.venv\Scripts\python.exe scripts\check_megasweep_scan.py "SCAN.csv" --background "REFERENCE.csv" --role n --output D:\check
.venv\Scripts\python.exe scripts\check_megasweep_scan.py "SCAN.csv" --mode PL --range 1.62 1.66 --output D:\check
.venv\Scripts\python.exe scripts\check_megasweep_scan.py "SCAN.csv" --mode PL --range 1.62 1.66 --only-clicks --output D:\check
.venv\Scripts\python.exe scripts\check_megasweep_scan.py "SCAN.csv" --background "REFERENCE.csv" --role n --only-clicks --output D:\check
.venv\Scripts\python.exe scripts\check_megasweep_scan.py "SCAN.csv" --mode PL --only-auto --output D:\check
.venv\Scripts\python.exe scripts\check_megasweep_scan.py "SCAN.csv" --mode PL --only-background --window 1.62 1.66 --output D:\check
```

Each run makes a new folder in `--output` with the pictures, the exports and `report.json`, which holds the time and the
errors of each step. Keep that path short. The scan and the usual results folder are only read. Use `--ratio` if the scan
has no record of the lever-arm ratio, `--peak` and `--point` for certain marks and points, and `--no-series` to leave out
all slices. `--only-clicks` measures how long each click takes until the page shows it, `--only-auto` runs PL Auto Save on
a copy of the scan, and `--only-background` prints the floor of the background and the smallest and largest integral of
all channels and of each `--window`. The exit code is 0 if all steps passed, 1 if one failed, and 3 if the file cannot be used in
this way. The last line then says why, for example that a reflection scan has no background, or that the columns are pixel
numbers without wavelengths.

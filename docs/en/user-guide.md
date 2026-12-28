# User guide

[Home](../../README.md) · [简体中文](../zh-CN/user-guide.md)

Use this guide for the desktop controls and scientific workflows. See [Data and exports](data-and-exports.md) for input tables, experiment folders, output packages and Origin import; [Background reference](background-reference.md) for detailed DRR background, P/N, fitting and BN comparison procedures; [Development](development.md) for source launch options and checks; and [Troubleshooting](troubleshooting.md) for problems.

## Contents

- [Workspace and common controls](#workspace-and-common-controls)
- [Finding and loading measurements](#finding-and-loading-measurements)
- [PL](#pl)
- [DRR](#drr)
- [Peak Analysis](#peak-analysis)
- [Compare](#compare)
- [Power Dependent](#power-dependent)
- [SHG Processing](#shg-processing)
- [MCD and MCD Peak Shift](#mcd-and-mcd-peak-shift)
- [Slides](#slides)
- [Tools, logs and saving](#tools-logs-and-saving)

## Workspace and common controls

Normal startup opens the native Qt Quick application. Independent Peak Analysis, DRR Analysis and MCD Organizer windows also use native Quick controls. The older Widgets application remains a compatibility option; launch instructions are in [Development](development.md).

Choose a workflow in the persistent navigation rail or workspace header. **Controls** or **Ctrl+B** hides the resizable parameter sidebar. Side-by-side plots hide the far-left rail to make room while retaining the parameter controls; the header still provides workflow selection and a navigation toggle. Switching workflows preserves their separate loaded data. Revisiting PL/DRR retains the figure, zoom/navigation state and spectrum overlays.

Use **View → Appearance** for system, light, dark or high-contrast appearance; the choice is remembered. Windows, dialogs and plots use Arial, including exported titles, labels, ticks, legends and annotations. Mathematical glyphs may use a symbol fallback. Appearance applies to independent analysis and background windows too.

PL/DRR start with a draggable **70% heatmap / 30% spectrum** split. **Hide spectrum / Show spectrum** is in the bottom-right footer. Spectrum captions are inside the axes. Spectrum Y limits follow the visible curves and X range in PL/DRR, Compare, Power, MCD and MCD Peak. Manual Y zoom persists until **Home** restores automatic fitting. The common plot toolbar acts on the active workflow, including Compare.

In a single DRR map, the filename can span two lines above the plot. Check each region’s range in **C limits** below the plot. **Side by side** keeps a colorbar above each map. DRR PNG exports always include the colorbars.

### Editing numbers

Typed plot/processing values commit on **Enter** or focus change. Label and unit edits also wait until editing finishes. Arrow buttons still adjust values; repeated display changes are combined after you stop. Pending plot refreshes or MCD recalculations wait while another number is being typed. Gate/cursor interaction remains immediate.

Decimal and scientific notation are accepted, for example `1e3`, `1e-6`, `-2.5e4`, within each field's range and storage precision. Integer fields accept scientific notation only if the result is an integer. Idle Quick controls omit trailing zeros:

| Input | Idle precision |
| --- | --- |
| Energy ranges and boundaries (eV) | 4 decimal places |
| Peak fitting/manual centers (eV) | 6 decimal places |
| Voltage and magnetic field | 3 decimal places; small tolerances 4 |
| Temperature, wavelength (nm), angles | 2 decimal places |
| Widths/distances (meV) | 3 decimal places |
| Intensity, color limits, power, ratios, coefficients | 5 significant digits |
| Counts, orders, indices | Integers |

Small nonzero values below `1e-3` and magnitudes from `1e6` use scientific notation. Focus reveals full configured precision, and more precise input remains supported. Formatting does not alter calculations, limits or exports. Legacy controls also compact idle text while retaining their storage precision and specialized DRR formats.

Color-limit arrows use approximately 0.5% of that minimum/maximum span, rounded to a 1/2/5 step: −100…100 steps by 1; −0.01…0.01 by 0.0001. Each product/region adapts independently after Auto or view restoration. Steps respect numeric resolution; equal bounds use their magnitude, or 0.01 when both are zero. Typed input commits at the editor's configured precision.

Mouse-wheel scrolling moves panels and lists without changing dropdowns, numbers, sliders, dials or active tabs. Click or use the keyboard to edit.

### Color range sliders

PL and DRR keep **C limits** in a fixed bar below the plot. One, two or three
regions share the row, with independent minimum/maximum handles, synchronized
readouts and **Auto**. Exact **Min / Max** inputs and **Fix** are in the left
sidebar. Dragging updates those numbers immediately, independently of the image
refresh rate. Type a value and press **Enter** or leave the field to apply it;
unfinished text is retained during refresh, and **Escape** cancels a draft.
Explicit numeric edits remain allowed for fixed endpoints. Narrow windows scroll
the slider row horizontally. The sidebar retains colormaps, region boundaries,
axes and other display options. DRR **Overall / Weak features** remain beside
the sliders; **Weak strength** is in the sidebar. In paired views, the product
selector chooses the colors being edited.
Compare uses its intensity regions or VP range; MCD uses one map range and its
existing shared color lock. Pure spectrum/curve panels have no color slider.
After zooming or panning, color **Auto** uses the visible samples in DRR, PL,
Compare, Power and MCD. Compare and Power pool the visible samples from each
channel. With a split Power map, **Auto color** recalculates both sides
independently. **Auto left / Auto right** adjusts just one side.

The nonlinear track retains the full editable data range when limits are
narrowed: drag outward for a wider view without a mode switch. Numeric entry can
extend the track. Positions are not proportional to values; read the numbers and
endpoint ticks. Fixed endpoints stay put during dragging. With zero centering
and both endpoints unlocked, dragging adjusts a symmetric range; exact numeric
edits retain their existing semantics. Previews are rate-limited from a 50 ms
target and adapt to rendering cost; release applies the latest range. Large
rectilinear maps use a temporary lower-resolution screen preview while dragging;
release and export use the full data. Color
edits do not recalculate Spectrum data or change its selected scan. Show/Hide
spectrum and the draggable heatmap/spectrum divider remain separate controls.

## Finding and loading measurements

Choose the experiment folder and then the sources for the desired workflow. PL and DRR have separate selections and a source/history catalog; recent folders and local file drops are supported. Dialogs start from the requesting workflow's folder and do not reuse stale filenames from a previous open/save request.

The PL/DRR measurement picker groups acquisitions, shows **Unprocessed / Partial / Processed** badges for groups and files, and retains chosen files while filtering or browsing. Search accepts space-separated keywords in any order, including history and full filenames, for example `YZ98000 760`. DRR group summaries show sample/position, conditions, file count and status; differing conditions appear first. Full filenames wrap, with tooltips and Copy filename for original paths.

Click or double-click an available filename to add it; its checkbox toggles it. In the chosen-file list, double-click, press **Delete**, or use **Remove** to remove a file. **Clear all** removes all chosen entries, including hidden or out-of-view files. **Selection actions** contains optional group/repeat additions. **Close**, the title-bar close button and **Escape** leave the loaded measurement unchanged.

The picker can show cached or filename-only rows while inspection continues. Group/repeat actions wait for compatibility checks. Explicit file choices can be submitted and are validated by the loader. Gate summaries combine set/measured channels only when their complete traces match; real differences remain separate. Equal frame-count endpoints are shown once, such as **541 frames**.

Reopening centers the most recently loaded file and acquisition group where scrolling permits. Successful loads update that position; browsing, cancellation and failed loads do not. Main-window **Clear** keeps the browsing position for the same folder and file type. Search/status filters still apply; manual browsing cancels pending automatic positioning.

Folder selection prepares PL/DRR catalogs in the background. During acquisition, lightweight rows remain usable while automatic checks wait for the source inventory to stay unchanged for three seconds; **Refresh** checks immediately. Hidden pickers keep watches and pending inspection active, without replacing main-window load/export status. Source/result changes trigger refreshes; logs and cache writes do not continuously restart scans. A failed directory probe preserves the validated list.

A newer **Load** supersedes the queued selection and cancels obsolete work cooperatively. The current file read or numerical operation may finish before cancellation takes effect. **Clear** and changing experiment folders also invalidate loads. Cancelled loads do not restore an old plot or show a load-failed dialog; a failed newest selection does not fall back to an older queued selection. Exports retain their captured data independently.

## PL

PL provides a one-file heatmap and spectrum workflow with source/history search, saved DAT selection, axis derivation/custom DAT labels, peak detection and single-spectrum Lorentz fitting. Use the toolbar's Gate and previous/next controls to inspect measured spectra. See [Data and exports](data-and-exports.md) for supported inputs and Y-axis choices.

### Display, regions and locks

The native Display page keeps **X/Y Min/Max**, each **Fix**, and **Auto** together. **Auto adjusts only limits without Fix.** Editing a number does not enable Fix. To let a locked endpoint follow data again, release its Fix before Auto. Color Auto uses the visible X/Y range and the selected energy region; Log uses positive finite samples only. If a region has no finite visible samples, or no positive samples for Log, its limits stay unchanged and Auto explains why it is unavailable.

**Linear / Log** tabs select both the plotted scale and the color controls. With **Side by side** enabled, both plots stay visible and the tab chooses which color bank to edit. Linear and Log have independent limits, including every regional endpoint. New PL displays default to **turbo**; a saved custom colormap takes precedence.

**Regions** selects one, two or three energy regions. Boundaries are shared between Linear and Log, while regional color limits are independent. Each region needs measured energy columns. Boundaries have individual Fix controls and an optional boundary display. Changing the region count preserves usable existing/shared boundaries and initializes new ones; three-region boundaries must remain distinct and ordered. Zoom retains their physical energies and shows only the visible intersections. **Clip outliers** remains a separate color option.

Invalid numeric drafts show an error and prevent switching color tabs. Correct the value or press **Escape** to cancel the draft. This avoids silently applying a draft to the wrong Linear/Log bank.

Successful saves retain exact-file display settings in the experiment folder and export metadata. Loading starts from defaults, restores compatible exact-file values, then overlays explicit manual locks; remaining automatic endpoints follow the current data/visible region. A fully compatible saved view retains its saved colors until Auto or an actual visible-range change. Explicit manual locks survive file changes and restarts; restored file locks do not become global manual preferences. Saved Y locks retain their compatible axis derivation/label context. A first save retains the existing processing-history/auto-next behavior. PL exports separate Linear/Log PNGs and one full-grid DAT; there is no extra combined side-by-side PNG option. Shared image-width behavior is described in [Data and exports](data-and-exports.md).

**PL Auto Save** (on by default; it has its own switch in the **Auto Save** panel of the status bar) saves the Linear and Log PNG and the DAT of every PL measurement that finishes after it was turned on. Older data are never saved unasked. The Y axis and ranges are those the PL page would open the file with, the colormap is always **turbo**, and no background is subtracted. PL gate maps of Megasweep are saved as all slices and one full-spectrum map; see [Megasweep](megasweep.md). Each repeated CSV gets its own maps. A file is saved only if its experiment record and its filename both say PL and its gate sweep is complete. DR/R never takes a file whose name says PL. If the record holds no laser wavelength and a BN, P or N background was measured under the same conditions, nothing is saved and the panel says **The record says PL, but this looks like reflection**. Without a laser wavelength the file therefore waits until its run has ended. If no such background exists, it is saved without an excitation wavelength. A file that already has a PL result newer than its measurement is left alone. New files always get a free name, existing results are never replaced, and results you delete do not come back. A failed file is tried again after 1, 5 and then every 30 minutes. New maps are added to the linked report of the sample. What was saved is recorded in `Processed Data/.pl_shg_auto.json`.

## DRR

DRR supports native CSV self/external references, precomputed DAT/XLSX maps, Gaussian second energy derivatives, SG energy derivatives and mixed derivatives. The native Display page uses the shared `Display.qml` controls.

- **Data** stays above the parameter pages, showing measurement selection, current background summary and **Background…**.
- **Display** controls axes and colors; **More display settings** contains the right Y axis, scale/clip options and display memory.
- **Processing** contains derivative controls and single-spectrum fits. Y-window controls appear only for the mixed derivative.

The main Quick DRR page starts with **Processing → Derivative processing → Auto D2E** on. The app estimates narrow peak widths and noise from up to 33 representative spectra, chooses one Gaussian σ for the map and computes the Gaussian second derivative on the measured energy coordinates. **Applied D2E** shows the result. For example, at a mean spacing of 0.324 meV, σ of 1.14 meV is about 3.52 pts. Here, pts estimates how many mean sampling intervals fit in one standard deviation. The local point count varies on an uneven grid.

To fine-tune narrow peaks, uncheck Auto, choose **Gaussian** and edit **Gaussian σ** in meV. The first switch to manual keeps the applied settings. Smaller values preserve finer details and amplify noise. Check weak features against the original ΔR/R and repeat scans. For **Weighted SG** or **Standard SG**, set the full window in points and the polynomial order. Recheck Auto to estimate the settings again from the source.

Gaussian uses data up to 6σ on each side and leaves unsupported edges, gaps and background transitions blank. These cells are `nan` in the D2E DAT: the derivative is not defined there, and nothing is filled in. The ΔR/R DAT keeps every measured energy. Short or inconclusive spectra use standard SG (21 points, degree 2, shortened when necessary) in Auto. A calibrated BN retains its validated standard SG settings. Export metadata records the actual method and parameters. First and mixed derivatives and the separate DRR Analysis window retain their own processing.

Use the toolbar's **Gate / Previous / Next** to inspect adjacent measured scan coordinates. **Analysis…** can add the current committed source to DRR Analysis or open its workspace. A derivative view sends the original committed source, avoiding differentiation of an already differentiated input.

### Live previews during acquisition

In native Quick, enable **DRR → Data → Auto Preview** and choose the experiment's REF folder. The switch starts off and the app remembers it. With an existing selection, click **Latest** to follow completed groups. Click **Live** to pause. The DRR page watches the folder and recent acquisition logs for changes and checks them in the background. A periodic check about once a second catches missed notifications. Browsing with **‹ Prev / Next ›**, clicking the plot or editing display ranges pauses navigation. **Latest** resumes it. With Auto Preview off, **Select…** keeps the manual workflow and **Latest** offers candidates to try with **Preview**.

After acquisition, the **Preview** frame shows the D2E map, reference type, color scales and spectrum while the interactive plot loads. You can pick points and zoom once the label disappears. Small windows and unsupported axes go straight to the interactive plot. This screen preview has no effect on exported data or images.

When you use **Prev** or **Next**, the previous plot remains visible with a loading notice while the app prepares the new group. Picking and saving are disabled during the switch. If loading fails, the previous group remains selected. If a new reference needs a manual choice, the Data panel shows the options. The app keeps two recent automatic previews in memory. Before reusing a result, it checks the current background choice, processing settings and input files, then reads the latest display history.

Acquisition logs let the app wait for all repeats and check row counts, gates and spectral grids. Older folders without logs rely on filenames and modification times. Files written in the last five seconds are skipped, but completion cannot be guaranteed. Saved choices and fixed references take priority. Per-file matching and calibration remain in **Background…**.

**Choosing between BN, P and N.** Up to two compatible files per type are compared on their D2E maps, with the same smoothing and energy range. The residual is the lower quartile over energy of the median |D2E| over gates, so strong peaks do not count. Types whose best file is above 1.25× the lowest residual are not used as the default. Among the rest, the type you last chose or saved in this experiment folder comes first, then acquisition order. Within one type, the file nearer in run and time is used unless its residual is at least twice that of the other. The residual measures weak structure only. It does not prove that a reference is physically correct, and a P or N reference can still contain sample signal. The limits come from one sample.

**Auto Save** (on by default; the app remembers your choice) calculates and saves ΔR/R and D2E as PNG + DAT for each available BN, P and N reference of every completed group. It starts with the last DR/R sample folder when the app opens, also if you never open DR/R. If a measurement finishes after activation, Auto Save also picks up unsaved groups completed earlier in that same logged run. It checks the experiment and run IDs, even if the newer group has already been saved. Measurements without a run ID and unrelated earlier runs that predate activation count as older groups. The first maps never wait for a reference. A saved group is saved again on its own only if it had no suitable background, if a type is measured that it does not have yet, or if its background is from another run or more than 60 minutes away and a new one is from the same run within 60 minutes. That happens once, after the run ends or pauses. Any other newer reference is only offered: open the group and click **Newer background · Use** to save this one group again with it. A group whose background you chose is not changed. Auto Save never deletes, moves, renames or rewrites a result: each automatic file gets a new name, replaced results stay in the folder, and only the default shown changes. The displayed energy range leaves out each side where the raw spectrum falls steeply. A side without such an edge is kept, and only the picture is affected: the DAT always holds the full range. Maps of one group share ranges and regions. Each one has its own color limits, and D2E limits are centered on zero. New maps use one region unless you confirm boundaries: split a map into two or three regions, then choose **Use regions in Auto Save**. They apply to the same device, spot, field, temperature, center wavelength and gate axis, at every angle and fixed voltage, and only inside the energy range shown when you confirmed them. Each region is scaled from its own data. Saved maps are not changed. When no BN, P or N can be used, Self First and Self Last are both saved as backgrounds of the group, marked temporary. The one shown first is the frame you last saved by hand for the same detector, or Self Last without such a save or without a detector name in the file. Once a measured reference exists it becomes the default. Both frames stay in the folder. If you saved only one of the two frames for a single file yourself, Auto Save adds the other one, keeps your files as they are and keeps your frame as the default. When a reference is measured later, it is added beside your result. Older groups are saved automatically, newest first, if the sample was measured within the last 7 days. This waits until a running measurement has been quiet for a minute. **Stop** ends it until the next app start and keeps the finished groups. For a sample not measured for longer, or after **Stop**, click **Process unsaved (N)**. The reference list switches between saved results, and your choice becomes the group's default. Other groups you saved yourself are not changed. A group already inside a saved average is skipped if that average holds one batch. Repeats whose finish times are more than 6 hours apart are separate batches: the file picker lists them as separate groups with their times. Auto Save compares the D2E maps of batches of the same measurement up to 48 hours apart, using one reference. When their strong features agree and show no gate shift, it also saves one average of them for each available background. A newer automatic average becomes the current one. The files of the older one stay. In a report the average keeps its own figure, separate from the single batches, and each change of its batches adds a version. Each batch keeps its own result, and averages you saved yourself are not changed. The default is recorded in `Processed Data/DRR/.drr_auto.json`. Only default results are added to a linked report. Expect roughly 11 MB per background, so about 22 MB for a group with only Self First and Self Last.

The status bar shows on every page whether Auto Save is on, the sample folder in use and the number of skipped files. Click it to turn Auto Save on or off and to see every skipped file with its reason. Each reason is written once per session to the application log. DR/R remembers its own last sample folder. If that folder cannot be reached at startup, the app opens normally and checks again every 30 seconds. Saving also continues while you work on another page: if you choose another sample there and its reflection is being measured, Auto Save moves to that sample. During a run the status bar shows, for example, **Saved 4 of 13 scans · Measuring TG−1.25BG=-4**. A parent folder of several samples is not processed.

A dual-detector scan counts as complete only when its experiment record says completed and lists both CSVs and the pair record, every line of the pair record names its run, the last state of every point is successful with both detectors, both CSVs are written to the end of their last row and hold exactly these points, and the points of all scans add up to the total of the experiment. This also applies to dual-detector files without any record beside them. If a repeat overwrites the pair record of one scan, the total can no longer be confirmed, so the other scans of that experiment wait as well. Numbered repeats such as `_001` do not affect earlier scans. A scan split over several CSV files, as after a changed wavelength axis, is not processed automatically. If anything is missing or contradicts, Auto Save waits and shows the reason, however long the files have been quiet. When a measurement reuses a filename, the record or the saved results of the earlier one never count for the new one. A file that is in use or on an unreachable share is read again. If one background of a group could not be saved, or only its D2E, just the missing part is tried again, after 1, 5 and then every 30 minutes, or as soon as its files change. If a BN, P or N reference exists but is not used, for example because its gates sweep or its center wavelength, exposure or number of averages differs, the list of skipped files names it with the reason. On a drive that cannot lock files, Auto Save stops and says so. Save by hand there.

**While a dual-detector run is still measuring, or after it was cancelled,** each scan is judged by itself. It is saved once it has all points planned for it in the experiment record, every point is confirmed for both detectors, and the next scan has begun or the run has ended. The planned number is read from the record and never assumed. Scans that take turns are each saved once their own points are complete. If the record holds no plan, or one that cannot be read, the files wait until the run is complete, the status bar says so and the application log names the column. `python -m core.drr_run_plan <record.experiment.metadata.json>` prints what is read from a record and which scans can be saved now, without changing anything. `python -m core.measurement_review <sample folder>` lists for each file its type and what says so, whether it is complete, which PL or SHG image it would get or why not, and the integration window and lobes of SHG. It only reads as well. Add `--below` for every sample in a parent folder. If the program ends without a final record, the last scan is accepted after 10 minutes without changes. In a cancelled run an incomplete scan is listed with its reason, such as **Stopped after 18 of 25 points.**, and is not used as a background. A failed run is still not processed automatically.

**Returning to an earlier version.** Versions before this one moved replaced automatic results to the Recycle Bin. They refuse the new `.drr_auto.json`, so their Auto Save stops with "Unsupported automatic DRR record." and changes nothing. They also cannot update a report that the new version has published: they report "NAS contains a newer or conflicting revision", and the published report stays as it is. Follow these steps: 1. In **Report**, turn off **Update report automatically after plot export** for every report and save the settings. Turn Auto Save off, wait for running uploads and close every DPTK window. 2. For each sample, copy `Processed Data/DRR/.drr_auto.json` to a safe place. Also copy the report settings `%LOCALAPPDATA%\DPTK\report-links.json` and every local report folder. 3. Install the earlier version and leave Auto Save off. Do not publish existing reports with it. If you need a report there, create a new one with its own output folder. 4. To use its Auto Save again in a sample, first rename that file, for example to `drr_auto_backup.json`. The earlier version then treats all results in the folder as saved by you. 5. Before returning to the new version, close DPTK and restore the file under its original name, together with the copied report settings and report folders. Then turn automatic report updates on again.

For a new group, the app filters measured BN, P and N files by acquisition conditions, logged settings, spectral grid and constant gates. Ranking considers the run, frame scatter, drift and the largest time gap. Measured BN can come from a separate spot. Auto Preview ignores the BN position label and still checks the sample, field, rotation and exposure time per accumulation.

**Accumulation counts.** PIXIS files store the mean over the accumulations, so their number is not a condition for BN, P or N and does not affect the order. For Andor this is not confirmed, and the following applies. BN selection prefers a matching count. If no compatible BN has the same count, a 400 ms × 5 measurement can preview a 400 ms × 10 BN. The preview shows **BN ×10, sample ×5**. The app does not rescale intensities by the count ratio. Before saving, verify that the instrument reports averaged intensities. P and N still require matching point labels and accumulation counts.

**Which measurements are averaged.** An automatic average needs every condition confirmed as equal: spot, polarization, rotation, power, temperature, magnetic field, fixed gate, scan direction, center wavelength, exposure, frames, detector and measurement setup. The run log confirms repeats that one run planned. Other files must state spot, temperature, center wavelength, exposure and frames in their names or logs, and any other condition that files of the same sample state. If one is missing, each measurement gets its own map. Powers from names, logs or the `Power_uW` column count as equal within 5%. Two readings of a power meter with the usual 3% calibration uncertainty differ by about 4.2%, and Compare groups use the same tolerance.

You can still select files with different conditions yourself. Before the calculation, red text names the conditions that differ and those that only some files state. The saved PNG title then says **mixed conditions**, and `average_conditions` in the metadata lists the condition of each file. Results that are already saved do not change.

A preview averages all frames in one reference file without calibration. Choose a reference if several types qualify. When none qualify, **Self Last** provides a temporary preview. The last frame may contain sample signal. A newly completed reference can update an automatic preview until you select a reference or save. Selecting from the list pins the reference and keeps the same display ranges when comparing on identical axes.

New previews show **D2E**. The app narrows the outer energy margins only when both ΔR/R and D2E support trimming. All scan rows and internal gaps remain visible. **Auto X** restores the full spectrum. Broad, persistently quiet gaps between strong and weak features can yield two or three regions with independent color limits. For features confined to a few gate rows, the app checks for same-sign support on adjacent scans and widens the automatic color limits to reduce clipping. Read each color bar when comparing intensities across regions. Ambiguous maps keep one region. Manual and restored layouts take priority. With automatic previews off, **Auto regions · D2E** tries the split separately. These suggestions affect the display only.

Click **Save PNG + DAT** once to export the displayed group and its current reference. The status bar shows the output folder after the export completes. A temporary Self Last reference, pending BN, different run, large time gap or unstable signal still appears as a warning in **Data**. Check that the reference is suitable before saving. If a source file has changed, reload it before exporting. Browsing alone never saves files.

### Recommended display ranges

The native DRR bottom **C limits** bar offers **Overall** and **Weak features** beside
each region's color limits, in addition to **Auto**. Check the product named
in **C limits**. All three actions use the visible samples for the selected
product and region, preserving zoom and **Fix**. **Overall** uses the 1st and
99th percentiles. **Auto** uses the 0.01st and 99.99th percentiles.
Recommendations apply to the current view and leave the single-region
derivative scale free to update for new or reprocessed data.
**Weak features** estimates variation within quieter energy
windows, separately from differences between their background levels. It also
keeps a central portion of the visible data within the color scale, so a quiet
patch cannot saturate most of a map with a changing background. Select
**Weak strength** (Gentle, Standard, Strong or Maximum), then click
**Weak features** in the region to apply it. The result reports the applied
limits and saturation percentage. Before numeric rounding and fixed endpoints,
Gentle/Standard/Strong/Maximum limit saturation to approximately 20/40/60/75%,
respectively. Weak limits stay within the Overall range, and stronger contrast
never widens them. These are display heuristics, not noise measurements or proof
that an enhanced structure is a real signal. Both actions retain Fix endpoints and the
selected colormap, including **RdBu_r p=0.60**. Linear weak contrast turns
**Center Zero** off; Log uses positive-data percentiles instead. These actions
change display values only, without smoothing, differentiating or discarding data.

**Trim empty X edges** proposes a range from the full measured maps, retaining
scan rows, color limits and region boundaries. It respects fixed X endpoints;
ambiguous edges are retained. Use **Auto** beside X to restore the full extent
(release Fix first for a fixed endpoint). Trimming does not change analysis or
exported numerical data, and a proposed edge is not proof of absent weak signals.

### Choosing a background

New CSV measurements first look for a saved background. Without one, background settings open automatically and no provisional Self plot is calculated. Cancel leaves the measurements waiting; use **Choose background…** to continue. Reload, returning to DRR and clearing a background do not silently choose Self or repeatedly reopen settings. Valid saved references, explicit Keep backgrounds and precomputed DAT/XLSX maps can load directly. Missing/conflicting references require review; **Reload** can retry saved-reference restoration.

The background window has one source-tab row: **Self, BN, P, N, P + N, Fitted**. Each tab owns its files and assignment method. Self has **First frame / Last frame**, with Last selected for a new draft. Frame changes edit the draft; Apply calculates the result. New BN/P/N/P + N drafts average all frames within a file, then average files equally. **Advanced tools… → Reference frames** retains explicit first/last overrides. Different gate conditions are not interchangeable repeats.

BN/P/N/P + N show available files on the left and selected references on the right. Available files are sorted by how well they fit the selected measurements: equal conditions first, then files with unrecorded conditions, then differing files with the difference named (such as `500 ms ≠ 250 ms`, reference first); among equals the closest in time comes first. Every file stays listed and can be chosen. **Use files** chooses shared references or measurement-specific assignments. Search edits the current source's draft; the add/remove gestures match the measurement picker. **Show all CSV files** and **Browse files…** expose other files. Switching source tabs retains each draft. P and N generation use independent single-role pickers with **Use selected / Close**.

**Advanced tools…** provides source-relevant P/N drafts/versions, fitting, composite editing, BN comparison and raw previews. **Back to background** returns without changing the selected type; existing custom references keep their type/files until you explicitly select another source. **Diagnostics** opens the last preview report. Detailed procedures and scientific validation are in [Background reference](background-reference.md).

**Apply background** validates and trial-loads the complete result before changing the plotted association. Failure or cancellation preserves the previous result. **Close** retains the applied reference. **Keep background across groups** keeps an applied common reference even after failed/superseded loads and revalidates it for every new group. Automatic BN comparison remains reviewable but does not automatically replace a kept reference.

Opening processed raw CSVs through **Load CSV** or the measurement picker restores the latest export's background for that exact selection: frame choices, member assignments, regional references and fitted settings. An explicitly kept reference takes priority. Incompatible/missing saved references stop loading with a review message. Ordinary reloads preserve subsequent manual background edits. **Load catalog** on the P/N page explicitly loads acquisition details and saved versions when needed.

Optional automatic BN comparison runs after loading in a cancellable worker. It preserves explicit original-BN choices and activates only a validated candidate after a successful trial load. Changed SG settings revalidate managed candidates; without a current joint certificate, the original measured BN is restored. Reports matching the current group, frame and SG settings can be reopened without repeating comparison. Exports retain measurement provenance and the actual fitted denominators.

### Product tabs, Auto and regions

In **Display → Colors**, **ΔR/R / Derivative** tabs choose the color controls to edit; they do **not** switch the plotted product. Selecting ΔR/R or Derivative in the plot controls also selects its matching color tab. **Side by side** keeps the current color tab. Each product has its own colormap and limits; region count and X boundaries are shared. Hidden values still apply to plotting and paired exports.

Minimum/maximum fields sit together with their Fix controls. Auto changes only the selected product's unfixed limits. **Auto X/Y/V** and regional Auto retain fixed endpoints; uncheck Fix or use **Restore Auto for this load** to release locks. One/two/three-region maps retain every measured point with independent color scales and original cell boundaries.

### Remembering a view

Successful native **Save PNG + DAT** exports remember X/Y/color ranges, one/two/three regions, boundaries, raw/derivative colormaps and limits, Fix choices and zoomed viewport. The legacy Widgets frontend also remembers these settings through its paired **Save both: PNG + DAT** action and PNG-only plot-toolbar save; the native main plot toolbar has no separate PNG-only save. Reloading the same file/group restores its latest saved view, including after restart. The captured view is saved only after successful export, under `Processed Data/DRR/.display_settings.json` and metadata sidecars; these travel with the experiment folder.

For a new file with the same filename wavelength center (such as `720nmc`), X range/boundaries can reuse a center template. Y/color remain automatic unless manually fixed. On a file change, X geometry follows this priority:

1. Explicit **Lock X range across files**.
2. The target file's own snapshot.
3. Compatible manual settings and local region edits for the same center.
4. The target center's template.
5. Auto.

The native app remembers region count, boundary positions and visibility, and the associated X range on this computer as you edit them. You can close the app or switch centers without exporting or checking **Fix**. Under **Display → More display settings**, **Restore this file's saved display** keeps each file or group's own edits. **Reuse X range / boundaries by center** lets files without their own view use the latest compatible layout for that center in the same experiment folder. If both options are off, the display panel reports that region memory is off. If the center is unknown or mixed, only the same file or group can reuse the layout. Incompatible spectral coverage falls back to Auto. Fixing one axis retains saved zoom on the other.

**Display → More display settings** can disable same-file/center memory, enable optional color reuse, or share center templates across experiment folders. Color reuse and sharing start off. **Lock X range across files** also starts off; enabling it locks current X geometry and active boundaries, including preset-restored values, across restarts. Status text and Fix tooltips explain scope.

When a saved or reused raw ΔR/R color range has no overlap with the current
**Auto** range, Quick recalculates that region on load or a background reference
change. A region with either endpoint fixed keeps its limits. Other regions,
the derivative scale and the axes retain their own settings.

| Fix label | Meaning |
| --- | --- |
| **Fix M** | Manual lock; X geometry normally follows the same wavelength center |
| **Fix λ** | Inherited wavelength-center template |
| **Fix F** | Current file's saved display |

Editing a locked value or toggling Fix off/on makes an inherited lock manual. File/center locks expire outside their scope and do not become app-wide manual defaults. Valid boundaries stay; out-of-range ones are recentered while retaining Fix source, with three-region boundaries ordered around valid fixed boundaries.

Manual **Fix M** Y and DR/D2E regional endpoints persist across restarts without export. Fixed Y retains axis choice and custom coefficients; whole-map D2E retains its manual color mode until Auto. Unfixed endpoints follow the next measurement. Releasing Fix updates restart memory. **Restore Auto for this load** releases remembered/manual ranges and disables the cross-file X lock. **Clear this center template** removes the center template and local region edits for that center while keeping individual file snapshots.

Raw view can defer hidden derivative computation and automatic colors until showing that product, requesting its Auto, or saving both products. Large-map Auto calculations run in the background; initial plotting can wait while controls remain usable. Obsolete source/SG/ROI results are discarded and current manual locks/edits are respected. Paired saves capture the data, ROI and pending colors together. Raw-only PNG-toolbar saves in the legacy Widgets frontend do not turn placeholder derivative limits into saved limits.

## Peak Analysis

Plot PL, DRR, Compare intensity or Power intensity, then use **Analyze…** at the right of the plot toolbar or the Workflow menu. The English analysis window runs in a separate process using a numeric snapshot. PL supports detection and optional multi-peak Lorentzian/Gaussian fitting. DRR supports peaks/dips for each supplied product; Compare/Power intensity use the PL adapter. VP is excluded. Repeated scan coordinates require explicit separation or aggregation; measured power values are not modified to hide repeats. Power's own peak workflow remains available for those datasets.

Snapshots inherit colormaps, limits, log/zero-centered normalization and regional scales. DRR has **ΔR/R / 2nd derivative** tabs above the plot; files have a separate tab strip (a single file shows its name). Products retain independent branches/results and share the selected scan coordinate. To enable a missing product, display and send it from the main app. Reopening the same numeric data refreshes display settings while preserving analysis; older saved snapshots need a new handoff for updated display metadata.

### DRR: find candidates, then filter

A new DRR handoff defaults to **All spectra in dataset** and the full energy and scan ranges. In **1 Find candidates**, click **Find candidates** to scan the full energy range of every spectrum and cache both polarities. In **2 Filter results → Keep**, choose **Peaks only**, **Dips only**, or **Both**, then click **Apply filters**; switching types reuses the cache without redetection. Choose **Current spectrum** under Spectra when you want to inspect just one row. Changing scope requires finding candidates again.

New DRR data start in **Auto from data** mode with candidate floor `0`. Find builds a broad candidate cache, then generates and applies initial filters from measured candidate metrics. The analysis panel shows candidate and retained counts. The recommendation is a heuristic starting point, not a physical classification; inspect and adjust it for your measurement. Detection runs in the background with progress and cancellation. **Detection settings** offers Off (SciPy `find_peaks`) or Savitzky–Golay smoothing, its window, and the candidate floor. Raw ΔR/R defaults to SG with an 11-sample window; derivative products default to local extrema, with optional smoothing labeled **Extra SG**. SG does not differentiate the supplied product. Changing the detector, SG window or floor requires **Find candidates** again; filters cannot recover features excluded by the floor or smoothing.

In **2 Filter results**, set the **Keep** type, **Keep range**, preset and quality thresholds, then click **Apply filters**. Draft range and threshold changes do not alter the result until applied. Filtering reuses the candidate cache: widen a range, change polarity or clear a threshold and apply again to restore matching cached candidates without redetection. **Full range**, **Follow plot view**, and **Custom range** choose the filter bounds; Adjust filters include spacing, maximum width/count and neighbor support. A preset such as Balanced, Sensitive or Strict deliberately excludes some candidates; **All candidates** and **Clear quality filters** remove quality cutoffs. Detection width is the width at half prominence, separate from fitted FWHM.

For map data with enough neighboring-spectrum evidence, the automatic recommendation compares seven filter proposals against the same continuity reference. Its heuristic score weights retention of weaker reference candidates at 45%, retention of all reference candidates at 25%, and removal of candidates lacking reference continuity at 30%; available terms are renormalized when evidence is missing. The bounded reference follows sustained, smooth same-polarity trajectories, allows one missing row at a time, and breaks at large scan gaps. It is used for scoring, not physical identification or ground truth: noise can appear continuous and real features can be isolated or move rapidly. When neighboring evidence is insufficient, including a single-spectrum analysis, the statistical starting filters are used instead.

After detection, **Suggest filters** recomputes and applies a recommendation from the cached candidates. Manually editing filter parameters or choosing a preset disables automatic overwriting; click **Apply filters** to use manual changes, or generate a new recommendation when desired.

After choosing the numerical filters, automatic DRR analysis enables **Remove isolated clusters** when sustained trajectories cover at least seven spectra and 5% of the candidates passing quality and neighboring-support filters. Cleanup preserves those trajectories, SNR ≥ 8 or unavailable SNR, and locally repeated same-type features: at least three distinct spectra within a seven-row window, with a width-based energy tolerance bounded to one–three energy samples. Large scan gaps break neighborhoods. These protections favor weak-feature retention and may also retain correlated noise. Single-spectrum analysis and insufficient evidence skip cleanup. **Details** reports the actual outcome. To restore removed points, disable **Adjust filters → Remove isolated clusters** and click **Apply filters**; **All candidates** also disables it. Saved manual choices are preserved; PL fitting is unchanged.

Enable **Preview excluded points** to show faded × markers on the map and selected spectrum. Only exclusions within the last applied X/Y range and feature type are shown. The panel counts the first failing condition (SNR, prominence, width, neighboring support, isolated cluster, spacing, or per-spectrum limit); hover near a marker to read its reason in the cursor bar and hover over that bar for details. Draft edits do not alter the preview until **Apply filters**. Hiding the preview does not change results. Older saved results need filters reapplied to generate explanations.

The sidebar separates **1 Find candidates** from **2 Filter results**. Detection always caches both peaks and dips; **Keep** controls only the retained result. Find also applies suggested or current filters to produce a starting preview. X/Y editors appear only for **Custom range**; single-spectrum analysis uses the selected scan row. Expand **Adjust filters** for numeric quality thresholds, **Detection settings** for smoothing and candidate floor, or **Details** for recommendation and exclusion explanations. **Find candidates** sits in the detection section; **Apply filters** remains fixed at the bottom.

The optional **Balanced** filter preset uses these starting thresholds. Prominence is normalized by the range of the full spectrum, not the selected X range.

| Product | Minimum SNR | Prominence fraction | Support out of 5 |
| --- | ---: | ---: | ---: |
| PL, Compare/Power intensity | 5 | 0.05 | 3 |
| DRR ΔR/R | 5 | 0.08 | 3 |
| DRR 2nd derivative / other labeled derivatives | 7 | 0.10 | 4 |

**Sensitive** lowers SNR by 2, halves prominence and lowers support by 1; **Strict** raises SNR by 2, multiplies prominence by 1.5 and raises support by 1. Their width thresholds use 2, 3 and 4 median energy-sample intervals for Sensitive, Balanced and Strict respectively; same-polarity spacing starts at 2 intervals. These sampling-based values are starting points, not instrument resolution.

### PL and shared controls

PL uses **1 Find peaks → 2 Check peaks → 3 Fit → 4 Results**. Choose all spectra or the current spectrum and an analysis range, then **Find peaks** to detect candidates and apply the default filters. Check them on the plot; changes under **Adjust filters** require **Apply filters**. Choose a shape and **Fit checked peaks**, then inspect residuals and save results. Fitting uses the reviewed candidates without finding peaks or choosing filters again. Return to any step to revise the analysis.

New handoffs default to the full map and full energy/scan ranges. Fits use supplied linear intensities without detection smoothing. Detection changes require finding again; pending filters block fitting, export and sending overlays. Shape or peak-selection changes invalidate fits while preserving candidates and filter values. Saved workspaces retain their choices.

New PL handoffs enable **Recover weak PL features** and **Auto from data**. Candidates have no relative-prominence floor; local raw-minus-SG noise and neighboring spectra provide editable screening. **Suggest filters** compares seven settings while protecting prominent, supported extrema, so a stricter drift setting cannot win by deleting the main branch. Manual presets and edits stop automatic replacement. Changing weak-feature mode requires **Find** again; existing saved analyses retain their original mode.

Weak-feature mode also proposes shoulders from three distinct curvature scales derived from the dominant peak width (a 5–9 meV central scale, evaluated at 0.8/1/1.2 times that scale). Orange hollow diamonds are **provisional shoulder landmarks**, not independently resolved peaks. Their measured prominence is zero; curvature contrast and seed width are separate heuristics, not peak height or fitted FWHM. A positive minimum-prominence filter excludes these shoulders. In map mode they require at least four-of-five neighboring-row support when support filtering is enabled. Raw data and its displayed intensities are unchanged. Close branches use mutual-nearest prediction with up to the configured missing-row gap; no missing measured points are invented, and large scan-coordinate gaps break tracking.

PL fitting limits automatic center drift, tries a second initialization for weak companions, and compares at most three one-component deletions using global and local BIC evidence on the same samples. Manual seeds are not pruned. This bounded comparison is not an exhaustive peak-count search or physical identification. Automatic analysis fits at most eight prioritized seeds per spectrum, retaining excess candidates as explicitly unfitted; more than eight manual/prominent seeds require user selection. Boundary hits, shoulder shifts and structured residuals remain review states. In fitted overlays, cyan circles retain detected positions, orange crosses show unconfirmed detections, and branch lines show valid fitted centers. **Show residual** and the current-fit summary expose model limitations; CSV/JSON and XLSX **Details** retain origin, quality and provisional-candidate fields.

In **2 Check peaks**, choose a spectrum on the map, then click a peak marker on the spectrum to select it. An orange vertical line identifies the selected peak. Drag horizontally to move it, double-click empty space to add a peak, or press **Delete** with the plot focused to exclude the selected peak. **Esc** cancels dragging or picking. Editing is disabled during pan/zoom, computation or pending result changes. **Edit current spectrum** also allows exact numeric positions followed by **Update selected peak**.

The review sidebar keeps only peak selection, Add, Remove and Next open. Under **Exact position / constraints**, set an exact position, width, allowed movement or **Fix center at this position**, then apply with **Update selected peak**. Edits affect this spectrum only and survive Find, filtering and workspace reload; **Reset edits in this spectrum** restores its automatic results. **Whole-map branch selection → Show all branches** reveals checkboxes for entire branches. Edits invalidate fits; continue to **3 Fit** to refit. Model comparison does not prune manually assigned peaks. A fixed center's zero standard error describes a constraint, not measurement precision. The review step gives the spectrum more height by default; manual Map size settings take precedence.

**4 Results** distinguishes detected positions, valid fitted centers and other/unconfirmed positions. **Save results** saves plotting tables in XLSX, a source-export heatmap overlay and complete analysis JSON together; CSV is no longer generated by default. **Save editable session** preserves the workspace for continued editing. **Show positions in main app** explicitly sends the overlay to the main application.

The optional **Asymmetric Lorentzian** adds unequal left/right widths only to the strongest seeded component. Other components remain symmetric, and the default Lorentzian is unchanged. Asymmetry is bounded to ±0.8; exported width is total FWHM. A smaller residual does not establish that weak components are reliably resolved: inspect boundaries, uncertainty and residual structure. JSON retains manual constraints, models, quality metrics and edit history; the default workbook contains numeric tables for plotting.

The plot is on the left and the controls on the right. **Map size** changes the map's share of plot height from 20% to 80%; **Auto** restores the scope-dependent layout. The choice is remembered per dataset. Results appear beside the plot, with **View all results** for the detailed table. Export is explicit; **Apply to main app** sends an overlay only when requested.

With **Zoom** active, drag a visible black-and-white rectangle over the desired plot area and release to zoom. Press **Esc** during the gesture to cancel it.

A fresh handoff initially shows the incoming datasets. Earlier workspace datasets and results are retained: choose **More → Show previous datasets** to display and select them. Closing the option returns to the current handoff. Reopening the same numerical dataset preserves its explicitly chosen analysis scope; legacy implicit DRR defaults are updated for the new workflow.

### Interpreting detection metrics

For ordinary extrema, candidate width is full width at half prominence, not fitted FWHM. DRR and legacy PL SNR is prominence divided by robust noise on the cached detection signal, per finite segment. Noise is MAD / 0.67448975 of residuals after an order-2 SG baseline of up to 51 samples; this baseline only estimates noise and never shifts/refits extrema. New PL weak-feature mode instead uses a local raw-minus-SG residual MAD window of up to 101 samples, with shoulder contrast separately identified. Segments under seven samples lack a noise estimate and are rejected when SNR filtering is enabled. SNR is a heuristic ratio, not confidence probability.

Same-polarity support is counted after shape/SNR filtering and before range cropping/branch association in sorted scan coordinates. Fixed presets use a base tolerance of `1.5 meV` per neighboring row; automatic filters estimate it from the data. The second neighbor has twice the reach. New DRR map analysis and **Suggest filters** enable **Adjust filters → Adapt matching to peak width**: when a base match fails, broad candidates may match within one quarter of the smaller width, capped at twice the base tolerance per row. Extra matches must be mutual nearest neighbors, with the second-nearest alternative farther by more than one quarter of the base reach. This allows limited peak-position jitter without declaring a branch connection. Narrow peaks, unavailable widths and zero base tolerance do not gain extra reach. Turn the option off and click **Apply filters** to restore fixed-tolerance matching without redetection. Saved choices are retained; older saved analyses, fixed presets, PL and single-spectrum analysis retain the previous behavior. **All candidates** disables the option. Required support scales at map edges; scan gaps above 1.5 median steps break neighborhoods. Counts do not recursively promote points. Strong support can shorten branch endpoints: lower support to inspect them instead of increasing smoothing. Applying a preset to an old cache computes missing noise metrics once, then reuses them. Exports/workspaces retain the original candidate pool and metrics.

### Branches, spectra, fits and overlays

In **Edit peaks…**, edit a name to rename, check inclusion or use **Exclude branch**. Names/IDs/colors survive reversible filter splits. **Connect selected branches** conservatively connects cached positions in adjacent scan rows; ambiguous matches stay isolated crosses and missing rows break connections. **Pick seed** opens separate manual tracking with its gap/noise settings.

Click the map or move **Spectrum** to inspect a measured spectrum. The mouse readout shows X/Y and labels; heatmaps also show **Z (nearest)** from the input grid before color clipping/normalization or extra smoothing. Hover for signal label/cell coordinates. Leaving the axes marks the last reading; data/view changes clear it. Log axes report physical scan values using displayed cell boundaries. Spectrum/residual Y is the actual mouse coordinate, not curve-snapped; missing coordinates/Z show `—`. Mouse motion only changes text and does not select a spectrum or run analysis.

For PL, **3 Fit → Fit checked peaks** fits the reviewed selection; **Show residual** displays residuals when fits exist. Choose detected positions or valid fitted centers for the overlay. **Apply to main app** sends positions to matching main-app heatmaps. Numeric source changes invalidate overlays; zoom/color changes do not rerun analysis. Toolbar **Size** sets marker area (default `4 pt²`) without detection/filtering or heatmap rebuilding, and is retained in workspace saves, exports and overlay packets.

**Save results** saves `_peak_results.xlsx`, `_peak_overlay.png` and `_analysis_settings.json` together. The adjacent **Save figure** button saves the overlay alone. PNG uses the main application's normal heatmap export renderer, preserving its layout, colors, title, colorbars and dimensions, with retained peak/dip markers overlaid. It is not the Analyze window's map-and-spectrum layout. Source export settings are captured when opening analysis and refreshed from the live main plot when saving, with numeric source identity checked. Offline exports retain the captured settings. Old histories without verifiable color limits require reopening from the main plot; automatic color guesses are not used.

For DRR, choose **Peaks only**, **Dips only** or **Both** under **2 Filter results → Keep**, then click **Apply filters** before saving. The saved markers use the applied result, as does XLSX; there is no separate image-only feature filter. Rejected-candidate previews are excluded from saved PNGs. Adjust **Size** above the map to change marker area (default 4 pt²).

When the main plot selects a wide PNG (for example 2.0×), **Save results** includes both the original 1.0× `_peak_overlay.png` and `_peak_overlay_2.0x.png`; **Save figure** also saves both sizes. They share the same data, colors and peak/dip markers. Only canvas width increases; height, font sizes and DPI remain unchanged. An analysis of d2E exports the d2E map and detections, not the original DRR signal. Repeated saves and save-as preserve existing files with matching sequence numbers.

The default XLSX contains numeric plotting sheets: **Peaks** and **Dips** for DRR; **Detected_peaks** for PL, plus **Fitted_peaks**, **FWHM**, **Height**, and **Area** after fitting. Each sheet begins with the scan coordinate and units, followed by stable branch columns and adjacent available standard errors (SE). Unreliable or missing values remain blank rather than zero. Area is the fitted component's full analytic area. Thresholds, candidate points, quality flags, failure reasons and edit history remain in JSON/session history. Details, Curves, Components and Settings sheets are not included by default.

Outputs live directly beside the processed file, preserving its complete experimental filename with readable ASCII normalization. Existing outputs are preserved using matching sequential `_02`, `_03` suffixes for XLSX, PNG and JSON; names are not shortened or given random/hash IDs. Raw inputs not yet exported use `Processed Data/PL` or `Processed Data/DRR`. **More** contains save-as and open-folder actions.

Analysis history is saved beside each processed file as `<full filename>_analysis_history.npz` when switching files or closing. Reopening loads only that file's history. Old combined workspaces and nested histories remain untouched while matching records are migrated in the background. `%LOCALAPPDATA%/DPTK/Peak Analysis` holds settings, handoffs and history path bindings/migration indexes/cache instead of an ever-growing combined workspace. **More → Restart** saves before restarting. Source-code/bundled-code restart requirements are in [Development](development.md).

Use the **mouse wheel** to zoom around the pointer, **middle-button drag** to pan, and **Home** (button or key) to restore the full range. **Zoom** rectangle selection remains available for precise inspection. Left-click continues to select spectra and edit peak positions.

## Compare

Compare provides its own native controls and plot workspace for coherent channel groups, manual channel assignment, intensity and VP, shared background correction, independent color limits, spectrum inspection and domain PNG/DAT export. It can render 2–4 selected files in a compare grid. Dialogs retain the requesting channel/workflow; switching pages preserves loaded data, and the common toolbar acts on the active Compare workspace. Its angle references carry into Power, while the two pages keep independent data.

1. Use **Select files…** to open the measurement picker. It lists the folder's coherent measurement groups on the left with their saved-history status; click a group to choose exactly its channel files, then **Load selected** (or double-click the group). Individual files can still be ticked, searched or added with **Browse files…**. The picker's history list filters groups by saved-export status. After loading, the **Measurement** section at the top of the sidebar shows the active group, its position in the folder (for example *Group 3 of 12*) and the file assigned to each channel; **‹ Previous** / **Next ›** (Alt+PgUp / Alt+PgDown) step through the folder's groups in the picker's order without reopening it, and **Auto Detect** reviews the assignments. The sidebar then follows the order of work: **Display**, color limits, axes, background and **Export**, where the saved-history line for the current selection is shown; the channel lists offer the files of the active measurement. **Manual channel assignments** allows explicit sources for KK, KKp, KpK and KpKp; **Swap KK / KKp** exchanges the first pair and stays in effect for the groups loaded next, until it is clicked again or **Auto Detect** is used; the assignment summary says when a swap is active, and it resets when another folder is opened. The four reference angles and the angle tolerance under **Angle rules** are remembered per experiment folder and restored on the next start; a folder without saved rules starts from the last ones used.
2. Choose **View → Intensity Compare / Valley Polarization**. Intensity **Channels** offers **KK + KKp**, **KpK + KpKp**, **All four** or **Custom**. VP requires distinct assigned KK and KKp sources.
3. Under **Background and VP**, use **Auto constant background** or enter **Constant background** after disabling Auto. **Also export VP from KK / KKp** adds VP when that pair is available.
4. Adjust X/Y, **Cursor gate**, spectrum visibility and color limits; Intensity and VP retain separate limits. Advanced **Keep bounds on Auto** locks individual endpoints. **Regional intensity colors** enables independent left/right colors and an X boundary for intensity; it does not apply to VP.

Advanced **Angle rules** selects rotation input/output mapping, K/Kp reference angles and tolerance; **Infer Angles** helps derive references. **Source and history filters** searches groups/filenames and filters export status; **Measured Y axis** selects TG/BG/Bias or a custom linear combination. **Export titles and filenames** previews the planned names before saving.

## Power Dependent

Power supports one header-table sweep (`Power_uW`, optional `stage_pos`, numeric wavelength/energy headers; one row per power) and legacy filename power series such as `37.96uW`. Numeric wavelength headers such as `752.5829` convert to energy, with rows sorted by power. Input details are in [Data and exports](data-and-exports.md).

### Choose a sweep or pair

Opening files enters the explicit selection workspace before plotting. **Choose Power Group…** shows newest-modified measurements first, initially 20; **Show older measurements** shows the rest. Rows show identity, date, channels and power range. Modification time orders groups and does not determine pairing. **Refresh** discovers acquisitions while preserving the view; search/status filters retain the selection draft.

Use **Open sweep** for one sweep, **Open comparison** for a unique pair, or **Resolve pairing** for ambiguous channels. **Details / Adjust pairing** shows full filenames and manual assignments. **Swap KK ↔ KKp** exchanges assignments and shows angles. **Open comparison** saves the group assignment in portable `.power-selection.json`; Cancel preserves the previous saved choice, and other groups retain theirs.

A single sweep needs no KK/KKp assignment. Intensity comparison needs two distinct channels. VP additionally needs spectral overlap and valid stage/power pairing. Different power grids are supported. A compatible pairing is suggested with a detailed override; repeated stage positions disable stage pairing, so use power interpolation. Switch **Intensity / VP** on the page after opening the pair.

Grouping prefers matching `*.experiment.metadata.json` sidecars (`files[].path`, `session_id`, `measurement_id`, and optional sample/position/temperature/gates). `channel`, `compare_channel` or `polarization` may identify KK/KKp. Without explicit identity, filename context remains part of the group. Whole-sweep polarization `deg` fields distinguish channels without splitting matching measurement settings; run suffixes and other conditions retain group identity. Bare `deg24`/`deg69` tokens are output/analyzer angles in Compare and Power. Unique legacy pairs can infer two output references within the group; the one nearest configured output K remains K. Suggestions use Compare's angle references.

Discovery includes measurement subfolders such as `power_sweep`; it excludes `Initial Data`, old/archive folders and analysis CSVs without spectra. Nested combinations remain under Processed. **Include filename-based series** is off initially; enabling it finds series with at least two distinct powers, separately per containing folder, avoiding unrelated PL names in the ordinary picker. Channel readiness and processing status are separate.

### Combine segments of one channel

**Combine sweeps…** combines sweep segments of the same channel. Combine KK segments and KKp segments separately, then assign saved sweeps for comparison. Review acquisition compatibility before saving.

Automatic setup selects a reference favoring valid direct calibrations, with coverage breaking ties. Correction subtracts separate backgrounds and scales added sweeps to that reference. Default review shows sweeps, factors and previews. **Advanced settings** can disable automatic setup to choose a reference, no scaling or known factors, plus background bands, exclusions, duplicate policy and metadata.

Scaling removes a separate background from every input. Backgrounds default to separate medians in a shared editable energy band, initially the highest 20% of the common spectrum; choose a signal-free band or use manual backgrounds. Known factors are supported. Overlap estimates do not extrapolate: power interpolation bridges only neighboring powers within 25%, and preview spectra must agree within 2% in measured power. Reports show pair count, factor scatter and spectral mismatch for the applied common factor. Estimated factor scatter or spectral mismatch above 10% rejects correction and blocks saving while keeping the affected sweep/preview visible. Limited coverage is marked provisional. Review saturation and exclude questionable spectra by their displayed 1-based power-order numbers.

Exact equal powers can keep the first, keep the second or average all contributions together; nearby powers remain distinct. Spectra use the first sweep's energy grid within shared coverage, linearly interpolated without extrapolation. Provenance preserves source rows and merge policy in CSV/DAT/JSON. Reusing the same original rows is blocked, even for renamed inputs.

Saved combinations live in `Processed Data/Power Dependence/Combined Sweeps` and appear under Processed. Editable descriptive names and source/settings fingerprints support **Open existing / Create another**. **Back to selection** keeps checked sweeps/review settings, including when adding another sweep. **Save and plot** opens the saved result; **Plot Setup** then controls it. Existing CSVs are preserved using numbered names on collision.

### Fit intensity and linewidth

Click **Analyze peaks**, or enable **Peak analysis → Intensity + linewidth vs power**, for heatmap, selected-spectrum fit/residual, integrated intensity and FWHM trends. The first analysis automatically suggests up to eight peaks and fits all measured powers. Detection normalizes sampled spectra separately across powers and channels, so bright high-power spectra do not dominate weak lower-power peaks. Suggestions still need review, especially for unresolved, noisy, crossing or short-lived peaks. Heatmap/spectrum occupy the left column; intensity sits above linewidth on the right. Default **Lorentzian** and optional **Gaussian** fits fit all peaks simultaneously across the full measured spectrum with a shared linear baseline. Plot zoom does not limit the fitted energy range.

For adjustments, use **Detect peak guesses**, **Add / Remove**, or **Spectrum clicks → Add peak on click**. With **Move selected peak**, click or drag a guess marker to place it; dragging stays between neighboring peaks. Center/FWHM fields are initial guesses, not measured results. These changes form a draft and do not repeatedly fit the sweep. Confirm the markers and click **Fit all powers** once; export stays unavailable until the applied analysis is ready. Peak 1 is the lowest-energy peak, with stable trend labels. **Advanced fit and display settings** contains the model, intensity metric and independent Y-axis scales. Integrated area uses the fitted component over the measured range (`a.u. eV`); **Peak height** uses amplitude.

Use **Issues only** to filter the results table, then **Next issue** to inspect each affected measured spectrum. **Manual refit selected power** edits guesses, center bounds and model, previews, then applies only to that channel/power. Other fits remain. Applied fits, manual corrections, power-law intervals and analysis display choices save automatically in local application storage. After reopening the same data, **Analyze peaks** restores the saved results without refitting. Data/background changes invalidate the saved results; unapplied drafts are not saved. Keep exporting the Power package for portable numerical results and provenance.

Noisy, unresolved or failed fits are flagged and omitted from trends. Click a trend point to inspect its spectrum. **Power Axis: Linear / Log** changes heatmap and both trend X axes without refitting; nonpositive powers disappear only from log views and remain exported. **Color Log** is separate. Intensity/linewidth have independent Y Log/Linear controls, default Log, including exported plots. Nonpositive Y is hidden with a note. Sparse powers retain normal cell boundaries without artificial white bands. Marker shapes identify source sweeps; colors identify peaks.

Fits run in the background. Once ready, the Power package includes `Power_peak_analysis` CSV, trend PNG and JSON with status, FWHM in meV, covariance uncertainty, centers, intensity and provenance. KK/KKp fit independently; VP is not peak-fitted.

### Fit a power law

**Fit power law…** in peak analysis or above the intensity plot fits integrated peak area to `I = A P^alpha` without recalculating spectra. Peak 1 starts selected; any peak combination can be fitted separately. Enter/drag limits, shared by default or independent per peak. Fit intervals are independent of plot axis limits.

The dialog shows exponent, regression standard error, counts, source-boundary warnings and an optional seven-point local-slope plot. **Suggest ranges near alpha = 1** searches for broad stable intervals with at least six points and half a decade, reporting when none is reliable. Suggestions remain exploratory and editable. Apply adds integrated-intensity overlays. Exports retain limits/results in analysis JSON, `_power_law.csv` and trend PNG. Regression errors exclude gain-calibration uncertainty. Use the Power workflow's export action to save its analysis package.

## SHG Processing

Choose a measurement to open the searchable file list. It includes CSVs in the experiment folder and its `motion_sweep` subfolder. In **Compare / Twist**, choose reference A and sample B. Press **Load selected** to apply the selection. Motion Sweep tables use the measured rotation (`rot1_actual` or `rot2_actual`), paired with the corresponding requested position. Older tables with `measured position`, `measured_value` or `SHG_angle` are also supported. The list shows whether the experiment record calls a file an angle sweep or a power sweep. Choosing the `motion_sweep` folder itself opens its sample, so that results are saved with the sample.

With **Automatic**, nothing has to be set. The peak is looked for within 6 nm of half the excitation wavelength, or of the recorded center if no excitation is known, in the spectra of all angles together. The integration window follows the width of the peak and is at least ±2 nm. The background bands keep clear of other peaks and laser light. If one side cannot be used, a constant from the other side is taken and named. All angles share one window, and in a comparison both files share the range that covers both peaks. Without a reliable peak the usual ±2 nm window is used, this is stated, and no angle is given. Drag an edge of a colored band in a spectrum, or edit a number, to set the window yourself. It then stays **Manual** for every file until you choose **Automatic** again.

**Use acquisition wavelength center** belongs to the manual window and takes the recorded center from a CSV center column or a filename token such as `450nmc`. When neither is available, the measured wavelength midpoint is shown as an estimate. Editing **Center (nm)** switches to manual mode. For a 450 nm center and the default ±2 nm half-range, integration covers 448–452 nm. The default background bands are 443–447 and 453–457 nm. The peak gate must be fully measured. Background fits can use partial sidebands when both retain enough measured samples. The summary and export record the center source and sideband coverage. Optional cosmic-ray removal replaces narrow positive spikes before background fitting and the summary states how many points were replaced. **Never cut the SHG peak** compares spikes inside the window with the peak shape of all angles.

The two persistent tabs, **Single file** and **Compare / Twist**, fit `I(theta) = I0 + A cos^2[2(theta-xc)]`. Comparison independently processes both sources, overlays the angular curves and reports `twist = (2/3) delta_xc`. A second angle, 60° away, always fits the same data, and both are shown. **90° phase branch** only changes which one comes first. No twist angle is given if one of the fits is uncertain, or if the multipliers or windows differ. **Swap reference and sample** reverses the sign.

**Half-wave plate** says what the motor angle means. Behind the sample, one turn of the plate gives four lobes and the motor angle is used as it is (×1). Before the sample it turns the polarization twice as fast and gives eight lobes (×2). **Automatic** fits both over all angles and needs R² ≥ 0.7 and at least 0.4 more than the other one. `hwpIN` or `hwpOUT` in the filename only confirms: if it contradicts the data, no angle is given. The horizontal axis states whether it shows the motor angle or the polarization angle. A multiplier that you choose is always used, with a warning if R² is below 0.7. **Use all angles** is on by default.

Settings saved by earlier versions reopen with their own window, multiplier, angle range and spike removal, and give the same result.
Tabs above the controls support left/right keyboard navigation. Background, exclusions, peak integration, angular fits, residuals and result tables stay in the workflow. Wide layouts show both spectra; compact layouts offer **Raw / Corrected** while retaining angular result/residual.

Use **Cartesian** for the angular fit and residuals. A single scan shows the fitted center `xc`. For a comparison, both views lead with the signed twist angle of sample B relative to reference A and its uncertainty. Choose **Polar** to inspect how often the measured intensity pattern repeats around the rotation axis. Each point uses its angle and integrated area, and the line is the fit. Unmeasured sectors stay blank. Titles show R² and name missing points. The fit uses a fixed model with equal lobes and does not classify the symmetry of the data.

**Save plots + XLSX** writes both views as `shg_angular.png` and `shg_polar.png`, together with the Origin-friendly workbook and settings JSON. All measured-angle spectra export as wavelength rows and angle columns. Optional CSV copies and full-band cosmic-cleaned spectra start off and do not trigger reprocessing. Use **Open folder / Copy path** after export. See [Data and exports](data-and-exports.md) for worksheet units and Origin instructions.

**SHG Auto Save** (on by default; it has its own switch in the **Auto Save** panel of the status bar) saves the angular and polar images, the workbook and the settings of every SHG angle sweep that finishes after it was turned on. Older data are never saved unasked. It uses the automatic window and half-wave plate setting with which this page opens a file, so the result is the same as **Save plots + XLSX** without other changes. If the peak or the fit is not reliable, the images are saved without an angle. A sweep counts once it has ended, also if it was cancelled or failed, or if its file has not changed for ten minutes. It must cover at least 90° unless it was completed as planned. The images name missing points and a turn that is not full, for example **318° of a full turn, 20 points missing**. Sweeps are never paired: choose reference and sample yourself in **Compare / Twist**. A comparison you saved does not replace the images of its single sweeps. Everything else, such as free names, retries, reports and the record of what was saved, works as for **PL Auto Save**.

## MCD and MCD Peak Shift

MCD loads a B-sweep CSV with numeric `B_T`, angle and wavelength columns. It pairs opposite-angle frames, subtracts optional angle-specific dark/offset spectra and normalizes each angle to its own near-zero-field reference. Inspect raw/corrected paired spectra and MCD linecuts at a chosen actual B field. Source, dark-reference and output-folder dialogs have separate roles; changing output folder preserves source selection.

Choose **Data → Select file…** in MCD or MCD Peak Shift to open the wide measurement list. Long names wrap in full; search by filename or folder and filter processing status. Review or copy the selected full path, then choose **Open selected**. **Browse files…** stages an external CSV in the same selector; cancelling preserves the current measurement.

Drift options include global gain, per-pair scale/offset and robust linear/quadratic spectral-background correction constrained to non-resonant intervals. New sessions default to global gain plus quadratic per-pair spectral baseline. **Select protected regions** opens a reflection plot: drag across each resonance to protect it. Only the active MCD(B) window and enabled protected regions are excluded; sufficiently wide unprotected intervals become blue background bands. Adding/editing/enabling/removing regions recalculates immediately before comparing linear/quadratic models on held-out points. Manual regions survive recalculation and reopening.

The full B–energy map shares the linecuts' energy window. Processing edits recalculate after a short debounce; **Recalculate now** retries. MCD(B) separates increasing/decreasing branches and supports signed mean, field-signed absolute mean and signed integral. Initially only signed mean is shown; it is the primary PNG/settings metric. Magnitude/integral remain optional diagnostics, and CSV retains all metric columns. Compact export includes map PNG/DAT, MCD(B) PNG/CSV, pair diagnostics and reproducible JSON settings.

**Peak center (eV)** above the ordinary MCD plot shows up to six recommended integration centers. Click an energy to update the MCD(B) window. These recommendations remain visible when the Feature catalog is filtered to Spectrum or History. If no reliable center is found, enter **Center energy (eV)** manually.

### Saved MCD Extract / Compare

**Open processed MCD Extract / Compare** catalogs saved MCD(B) without raw reprocessing. Filter by doping/E-field tolerances, integration-energy ranges, integration widths and nearby-energy groups, with individual inclusion/exclusion. Choose automatic/explicit ordering, ascending/descending direction and palette.

Increasing traces use solid lines/filled markers; decreasing traces use dashed lines/open markers. Preview and PNG place branches on separate axes with shared scaling and an external legend. Extraction creates a descriptive Origin-ready XLSX with **Increasing, Decreasing, Slope Summary**, a PNG and settings JSON. Branch sheets contain X/Y pairs, fitted curves, slopes/intercepts, counts and R². Optional branch CSV starts off. Missing temperature resolves from measurement JSON or original CSV before filename fallback, with provenance retained.

### MCD Peak Shift and Organizer

MCD Peak Shift reuses accepted processed MCD products without reloading. It supports raw/derivative feature tracking, actual-field selection, field fits and manual feature merging. MCD Organizer opens separately for saved-series comparison, energy grouping, slopes, Curie-Weiss fitting, field/temperature range scans, batch theta analysis and scientific export. Tools exposes the independent Organizer entry.

In Peak Shift, choose **Save PNG + CSV** to save the result plot, data and settings under
`Processed Data/MCD Peak Shift/<source>_PeakShift/`. The PNG shows valley splitting, shift from zero field
or absolute peak energy for the displayed methods and sweep directions. Saving the same peak location,
method and result updates its output set. Other analyses and older timestamped exports remain available.
The report keeps previous plot versions.

## Slides

Open **Slides**, choose the existing `.pptx` to edit, then build the source/queue/preview workspace. **Insert live** changes that exact deck while open in desktop PowerPoint without saving; **Insert and save** changes the same file whether open or closed. A separate copy is optional.

Offline file generation uses the bundled `python-pptx` library and does not require PowerPoint. Live insertion requires Windows and desktop PowerPoint; the Windows release includes the Python integration bridge.

1. Search PNGs recursively under the experiment's `Processed Data`; sort by modified time or name. Full filenames wrap.
2. Filter MCD Combo maps and MCD(B) separately, or add the newest matching pair from the same subfolder. Folder badges/queue warnings expose mixed MCD folders.
3. Select in order, drag the queue to refine it and preview planned slides.
4. Choose 1–12 images per slide, including 2×4, 3×3 and 3×4 layouts for 8/9/12.
5. Add optional short captions as editable PowerPoint text. A/B/C panel labels start off. PNG sources are never altered or cropped.
6. Insert. A recovery backup and sidecar manifest protect the deck and prevent duplicate insertion of the same saved plot.

Launcher/PowerPoint setup and platform requirements are in [Development](development.md) and [Troubleshooting](troubleshooting.md).

### Edit an exported PNG with DeckCraft (Windows)

With the Explorer integration configured for your Windows account, double-click
the `.pptx` in Explorer as usual. DeckCraft opens the presentation and DPTK is
available when you double-click a plot. For a presentation saved inside an
experiment, DPTK looks for its `Processed Data` folder automatically.

Install DeckCraft separately. If DPTK cannot find it, set the Windows user
environment variable `DECKCRAFT_EXE` to the full path to `deckcraft.exe` and
restart DPTK. If DPTK reports that the presentation is already open outside its
DeckCraft session, save and close that window before reopening from DPTK.

To open a deck from DPTK, select the experiment folder containing your exports, then choose
**File → Open in DeckCraft…** and select an existing `.pptx`. If you already
selected a presentation in **Slides**, use **Open in DeckCraft** in the toolbar.
Keep DPTK running while you edit the presentation.

1. In DeckCraft's regular editing view, double-click an ordinary embedded PL or
   DRR plot to open its saved numerical map and display settings in DPTK.
   If DPTK asks you to locate the original export, choose the PNG that still has
   its DAT and metadata alongside it. If Windows keeps DeckCraft in front,
   select DPTK in the taskbar.
2. Adjust the display and use **Save PNG + DAT** in DPTK to update the picture
   you opened from DeckCraft. The status bar and **Log** show the result.
3. Review the updated picture in DeckCraft, then press **Ctrl+S** there to save
   the presentation.

Each save creates a new PNG, DAT and metadata version alongside the original.
If the target picture has changed or its window has closed, the new files remain
available. In DeckCraft 0.18.1, **Undo** restores an ordinary picture in one
step. A cropped picture takes two steps because its crop is reapplied.

### Generate a report from the analysis pages

Use **Folder…** to select an experiment. The first time, a second picker asks where
to keep its HTML report. Choose a separate folder for that sample, such as its
Dropbox folder. DPTK imports existing results and remembers the pairing locally.
Canceling the second picker leaves the experiment open. **Link report…** or
**File → Link report folder…** opens the picker again. On narrow screens use **More**.

Continue exporting on the usual analysis page. **Open report** opens the report
in a browser. **By Measurement** and **By Date** share the same plots, notes and
history. Check the date source under measurement details. Missing acquisition
dates fall back to the filename, source modification time or export timestamps.
Use the language selector to switch between English and Simplified Chinese.
The browser remembers the choice. The setting applies to the report interface,
and plot images and custom text appear as supplied. The visible report checks
for updates every 10 seconds and checks immediately when you return to it.
Checks pause while the tab is hidden.

PL, DRR, Compare, Power, MCD, MCD Peak Shift, SHG and Megasweep contribute plots to
the same HTML. When DPTK can match exports from the same PL or DRR repeat series,
a result such as `avg8` updates its `avg1` plot and keeps the earlier version in
the history. Reports use completed exports. Process new raw CSV measurements in
their analysis page first. The report can draw from older Peak Shift result CSVs
with matching metadata and labels the quantities available. Open movies and
standalone workbooks in their export folders. Use **Report → Import results** to
import existing results in the experiment's `Processed Data` tree. Custom output
folders contribute the explicit artifacts returned on save.

For DRR, one average can span several rounds. For example, `rep01` through
`rep06` followed by `rep01_001` through `rep06_001` makes `avg12`. The report
checks the recorded CSVs for gaps and duplicate numbers, regardless of file
order. It shows the highest verified count first. An unsuffixed single scan
takes priority over a numbered one such as `_002` when both match the same
window. Ambiguous numbered scans and different background types stay separate.
Changing only the colors or title of a view on the same DAT adds a history
version. The earlier image and its **Full X** preview stay together.

When a higher-count DRR card covers all the same products and widths, expand
**Other results** below the section to see related scans with fewer repeats.
Their histories and original DAT links stay separate. The Y range must match.
Each X endpoint may differ by up to 10 meV or 10% of the narrower span,
whichever is smaller. A manual placement or a note keeps a card in view.
Cards identify the background, including N, BN and Self. A date filter that
excludes the higher-count card shows the matching earlier scans directly.

Results of the same PL or DRR measurement share one card. PL shows Log and can
switch to Linear. DRR shows D2E and can switch to DR/R. The card and enlarged
view start at 1× when available. If you exported a wide PNG, you can choose
2× in the enlarged view. The card keeps the ordinary width. The page loads only the image
on screen. Each result keeps its own history, and an automatic update keeps the
result, version and zoom you chose. DPTK merges plots only when their source
files, background, averaged repeats and X/Y ranges match. Any other plot keeps
its own card. Filtering by **Product** shows that result on each card.

For DR/R and D2E, set the X range of interest and save once. **Focus** opens
the PNG you saved. Choose **Full X** on the card or in the enlarged view to see
the entire measured X range. The Y range, color limits and region boundaries
stay the same. The range choice follows you between DR/R and D2E. If the
original already covers all X values or a preview is unavailable, only the
original appears.

DPTK builds the extra PNG from the matching local DAT during report import.
It reuses that image for other X windows with the same data and display
settings. The report stores images in `.assets` and leaves DAT files in the
experiment folder. A standalone share includes the available previews so
readers can switch ranges offline. To add previews to older results, use
**Report → Import results** on a computer with the original exports.

Plots already in a report merge after DPTK checks them again on a PC that has
their exports. Start DPTK there or use **Report → Import results**. Use the same
DPTK version on every PC that writes to a report. An earlier version returns the
page to one card per plot.

On Windows, opening **DPTK Source** starts a separate report updater when at least
one linked report has automatic updates enabled. The updater comes with DPTK and
runs after you close the app. Open DPTK once after signing in or restarting
Windows. Use **File → Keep reports updated after closing DPTK** to turn it off.
DPTK remembers your choice. While enabled, the app monitors its background
helper. The helper restarts the update worker after an unexpected exit, even
after the app closes. If the helper itself stops while DPTK is closed, reopen
DPTK. **Report data last synced** shows when the displayed data was last
published. **File checked** only confirms the browser checked the local HTML.

Startup imports existing matching exports. The background updater imports changes
made outside DPTK after the exports stabilize, typically within 20–40 seconds.
Saving in DPTK updates the report directly. The NAS copy follows 20–40 seconds after the last
save. While you keep saving it is published about every 3 minutes, not after every plot. After you
close DPTK, the updater publishes what is left without this wait. If the PC goes down first, it is
published the next time DPTK starts. For a one-time check of automatically
linked reports, run `python -m core.report --sync` from the source checkout with
the DPTK Python environment active. The command runs independently of Qt.

**Automatic reports of new samples.** On by default. Turn it off with **File → Create reports for new samples
automatically**. The choice is kept. When a sample folder (named like YZ900, YZD900 or D900, with `Initial Data`)
gets its first complete DR/R result, DPTK creates a report in `Reports/<sample>`, links the folder, adds all
existing results and waits to publish it on the NAS. Automatic and manual saves both count. Parent, temporary,
backup and network folders and unclear names are left alone. A sample whose acquisition records confirm no
measurement finished in the last 7 days only shows a **Create report** button. A single finished scan that Auto Save
has saved is enough, also while its run goes on or after it was cancelled. Copying or touching CSV files does not
count, and older data without records waits as well. The status bar says whether the report is published, waits for the NAS, or was not
created and why. When you choose `Initial Data/REF` in DR/R, DPTK uses the sample folder it belongs to and saves in that
sample's `Processed Data`, never beside the raw data. Results saved in REF earlier stay as they are.

- Set the NAS folder that holds all sample reports once per PC with **File → NAS reports folder…** or
  `python -m core.report --nas-folder "<report-share>/_dptk_reports"`.
  Until then reports stay on this PC. DPTK never derives the folder from other reports or mapped drives. Setting it
  once also publishes the reports that already exist.
  Choose the parent folder of all sample reports, not the folder of one sample. Each sample is published to its own
  `<sample>` folder in it.
- While the NAS is away, the report stays on this PC. The Windows background updater publishes it later. Keep
  **Keep reports updated after closing DPTK** on.
- Clearing (`--nas-folder -`) or changing that folder stops automatic publication at once. The reports wait for the new
  folder. Reports enrolled one by one with `--nas-link` are not affected.
- A report that already exists in the sample folder is neither imported nor changed. Connect it yourself with
  **Link report folder…**.
- A report of the same sample that is already on the NAS is never replaced, whichever PC published it.
- **File → Unlink this sample's report** stops updates and publishing. It deletes nothing and is not undone automatically.
- `python -m core.report --data-folders "D:/data"` limits this to samples directly in those folders. `-` removes the limit.

**Optional NAS publishing.** On one Windows PC with access to the linked
report, choose a dedicated directory on the share. Its last folder name must
match the device ID. To publish Demo and enable future updates, run
`python -m core.report --nas-link Demo "<report-share>/Demo"` from the source
checkout. Keep automatic report updates and the Windows background updater
enabled. The destination is saved on this PC only. If the first copy fails,
the enrollment remains active and the updater retries.

Save a plot once in DPTK. After the local report settles, the updater checks
the published files and copies missing images in the background. Open
**Report → Settings → Open NAS report** to view the device page on the website.
With `nas.site_url` configured, DPTK appends the encoded device name to the
HTTP(S) address, such as `https://reports.example.org/reports/#Demo`.
Leave the fragment out of the setting. A binding without a website setting
opens the linked static page.
The website reads `report.json` and `images/` and can match a selected version to
processed files by SHA-256 digest. The status line shows the published revision.

Hiding a figure only affects DPTK. A figure already on NAS stays there with its ID, position and versions.
A new average is added to the history when its measurement window moved on, or when batches were added to the
same window. The number of scans and the export time alone do not decide. Older or unclear averages are kept locally.

Until a device map is added, an automatic report shows a picture that says it is not registered.
NAS publishing needs a device map, and every listed point must be placed on it. Otherwise the previous
NAS report is kept and DPTK shows what to fix.

To publish a result only after its DAT, metadata and PNG are complete on the NAS, run
`python -m core.report --nas-data DEVICE "NAS copy of the experiment folder"` once. DPTK then copies these
finished results first, checks them, and updates the report last. Until then the previous NAS report stays
online and DPTK keeps trying. Raw acquisition files are not touched. Add `--wait-for-backup` if another
program copies the files, or use `-` as the folder to turn this off.

**Also publish index.html to NAS** is on by default for each local binding.
After verifying the website, turn it off to leave existing static pages untouched.
Local HTML and standalone snapshots remain available. Static page failures or
unrelated pages on the share do not prevent publication of the images and JSON.

DPTK uses device and run identities in acquisition metadata to report `running`
or `finished`. Failed, cancelled and uncertain runs omit `status`. Status changes
advance the revision even without a new plot. `synced_utc` keeps the time of
the last data import. DPTK publishes visible figures and
their history, captions, notes and the device map. DAT files and local editor
links stay out of this copy.

Use `python -m core.report --nas-sync Demo` for an immediate retry or
`python -m core.report --nas-unlink Demo` to stop publishing. Unlinking or
hiding a figure leaves previously copied files on the share. Changing the
experiment or report folder requires enrolling the new binding separately.

**Report** also lets you place points on a device image, map aliases such as
`pa, pan1`, list materials from top to bottom and edit figure notes or visibility.
For a sample-specific analysis chat, open the report folder and use `REPORT.md`.
Edit `layout.json` to set the order, sections, captions or exclusions, then
choose **Refresh layout** or run `python -m core.report "<report folder>"` from
the source checkout. DPTK preserves that file when adding results. Direct changes
to generated HTML block replacement until you reconcile the changed copy.
A title, section or note entered for one result applies to its whole card.
Hiding applies to that result only. Results assigned to different sections
appear separately.
Plots without a section follow the last section that shows the same position.
Without such a section they follow the last section for the same point, or
come last. A series whose filenames carry a fixed gate voltage, such as
`TG−1BG=5`, is ordered by that voltage and then by angle, whenever each
plot was measured. Series along different gate axes, such as `TG−BG` and
`TG−1.12BG`, are ordered separately. A voltage measured later joins the
section that already shows its series, and the whole series takes the place
of its first plot listed in `order`. A series spread over several sections
is left as it is. Other plots listed in `order` in `layout.json` come first.
A plot of such a series whose title still repeats the filename is shown with
a short title made of its position, angle and fixed voltage, such as
`pan1 · In 30° · TG−BG = −10 V`. The filename stays in the measurement
details. A title entered in the Report page or `layout.json`, or typed in
DPTK before the export, is kept. Clear a title you entered to get the short
one.

When the sample moves to another setup, wait for Dropbox to finish syncing
the whole report folder on both PCs. The first time you use that setup, link
its local experiment to the same report folder. Earlier figures and their history
stay in the report. Avoid simultaneous writes from two setups.

If two PCs still change the same report at once, Dropbox leaves an extra copy with
a suffix in parentheses, such as `catalog (… conflicted copy 2026-12-18).json`.
DPTK then pauses updates to that report and names the copy. Move it out of the
report folder and use **Report → Import results** on each PC. Display changes
recorded only in that copy need saving again.

If a power cut or crash interrupts an update, the same PC finishes the page on
its next update. Other PCs wait until the page has synced.

**Open HTML** opens the local viewer for one device. With a configured NAS
template, start in **Overview** and
select a spot and experiment in the measurement map. Use **View all plots** and
**Choose plots to compare** to inspect several plots together. Open **Local figure search**
to browse by date or filter by spot, position, angle, scan and product. This separate
index leaves the shared NAS measurement map and polarization groups unchanged.
Earlier processing versions stay available. Each figure can have multiple versions
and each version can have both a focused and a full-range preview. Batch times require
verified acquisition records. A current average requires all recorded inputs in one batch.
The public build includes the built-in viewer. Sites with a reviewed v17 template
ZIP can set `DPTK_REPORT_TEMPLATE_ZIP` to its absolute path on local storage and
`DPTK_REPORT_TEMPLATE_SHA256` to its SHA-256 obtained separately from a trusted
source. New renders use the built-in viewer if the package is unavailable or
incompatible. Already rendered reports remain usable offline.
To enable signed template updates, obtain the publisher's SPKI DER public key
and verify its SHA-256 fingerprint through a separate trusted channel. In the
DPTK source environment, enroll once with:

```text
python -m core.report.template_store --enroll PUBLIC_KEY.der SHA256_FINGERPRINT HANDOFF_DIRECTORY
```

Use an absolute handoff directory. DPTK pins the publisher locally. The
publisher signs the original UTF-8 `latest.json` bytes using RSA-3072 PKCS#1 v1.5
with SHA-256 and places the raw detached signature in
`DPTK-NAS-UI-v<N>.json.sig` alongside the versioned ZIP. Obtain the expected
fingerprint independently of that directory.

DPTK checks shortly after startup and every 30 minutes while open. **Help →
Check NAS Report Template for Updates…** also checks on demand. The helper
verifies the signature, ZIP and offline compatibility before activating the
local cache. Network timeouts and rejected packages leave the last usable
template available. Installed templates are used on the next report render.
The updater leaves existing HTML files alone.

Run `python -m core.report.template_store --rollback` to use the previous
cached template and pause installs. The reviewed v17 package or built-in
viewer remains available if there is no previous usable cache entry. Run
`python -m core.report.template_store --resume` to permit checks again.
The recorded highest accepted version still applies.

Opening an existing file leaves it intact. Use **Refresh layout** to render it
with the active template on demand.
A template change alone preserves the report revision. **Settings → Open NAS report** opens
the website for cross-device search and downloads. Local viewing works offline. The single-file
share and optional NAS static page retain their existing layouts.

For viewing only, sync the HTML and its complete sibling `.assets` directory
and open the local HTML in a browser. No DPTK installation or local folder
mapping is needed. **Export single HTML**
creates an optional offline copy of the visible plots and their history with
no edit connection. The live HTML and this snapshot can contain scientific
results and source filenames. Review them before sharing.

### Open a plot from a linked local HTML report

Start DPTK, then open the local HTML file in your browser. Click a plot to enlarge it.
Double-click a linked plot or choose **Open latest in DPTK** in the enlarged view.
Allow local connections only for a trusted report. Viewing works with DPTK closed.

Compare, Power, MCD, MCD Peak Shift, SHG and Megasweep reopen the original analysis
page using the recorded measurements and export settings. Power trends are refitted
from the saved model. Keep the original measurements, backgrounds and complete export
packages in the experiment folder. Missing files, outdated paths, unreproducible peak
selections or PNG-only custom exports can prevent editing. Use the page's usual save
action. Unambiguous edits retain plot history. Separate analyses get their own plots.

For PL and DRR, adjust the axes or color limits, then click **Save PNG + DAT** once.
DPTK reuses the linked DAT and saves a new version of that plot in the report's
adjacent `.assets` folder. Saving an unchanged view skips the write. The PNG stores
the current view and up to ten previous sets of display settings. Reopening the plot
loads the latest view. Keep the linked export and its metadata, including any older
numbered files such as `_HTML_01`. Use **Check now** or **Refresh** on an individual
plot to check manually.
The original files, PowerPoint slides and peak summaries stay unchanged. Open the
original measurement to change the background or numerical processing.

Only reports configured on this PC can use this feature. DPTK reads the local mapping
from `%LOCALAPPDATA%\DPTK\report-links.json`. While running, it listens on loopback
and accepts only previously linked figure IDs. Link the data again on another PC.
Only a standalone or older embedded HTML file works without its assets. To turn off the connection, quit DPTK
and move the configuration file out of that folder.

### Edit a dragged PNG from PowerPoint (Windows prototype)

Keep the native app running and select the experiment folder containing the PNGs.
Drag an exported PL/DRR PNG from File Explorer into desktop PowerPoint as usual.
Double-click the picture in normal editing view to open its saved numerical map
and display settings in the app. The first lookup checks PNG image content under
that experiment's `Processed Data` folder, decoding only matching candidates.
If no identical PNG content is found, it falls back to decoded pixel comparison. If PowerPoint
compressed the picture, or several exports look identical, choose the original
PNG in the association dialog. PNG, DAT and metadata must remain together.
Pixel comparison after recompression can take longer in a large experiment;
progress and errors appear in the app's status bar and **Log** in English.
If Windows leaves PowerPoint in front, select the app's taskbar button; the
requested figure is already loaded. The integration does not force foreground focus.

Adjust display ranges, colors or regions, then use **Save PNG + DAT**. This creates
a new `_PPT_XX` version beside the original and updates pictures associated during
this app session. Save verifies the new PNG against its newly written metadata,
without scanning unrelated export sidecars or decoding the entire experiment again.
The DAT is copied without recalculating backgrounds or derivatives.
Load a measurement normally to change numerical processing. PowerPoint is not
saved automatically: use its usual **Ctrl+S** after reviewing the update.

Opening and updating support ordinary embedded PNG pictures and filled picture
placeholders without grouping, animations or action links. Updates use PowerPoint's
native **Change Picture** command, preserving the existing picture and empty slots.
Updates prefer a direct clipboard transfer to avoid the file dialog. Supported
clipboard content is restored; newer content copied during the update is retained.
Complex clipboard formats, including Office objects, use the file route without
replacing the clipboard. In that case the English Windows **Insert Picture**
dialog briefly appears and is completed automatically. Wait for the update to
finish before interacting with PowerPoint.
Position, size, crop, rotation and stacking order are restored and checked, along
with the embedded image pixels. Unrecognized dialogs fail with an English error.
The app attempts to restore the original image if post-update validation fails.
English warnings identify pictures that overlap an updated image. Secondary
and logarithmic Y axes are not supported in this editing path. App exit disconnects
the integration; ordinary picture viewing remains available in PowerPoint.

After an image has been identified, a local path hint accelerates later opens,
including after an app restart. The hint is revalidated against the current PNG,
metadata and PowerPoint image pixels. The app reports opening immediately and
loads the DAT in the background. The first uncached or recompressed image may
still need a broader lookup.
The app prepares PNG headers and metadata in the background after selecting an
experiment folder. A double-click interrupts this preparation to prioritize the
requested picture. Matching screens PNG chunk lengths before reading image
payloads, then verifies pixels. The English log reports export search time,
including worker queue time but excluding the earlier PowerPoint image read.

For a saved presentation, opening a figure can establish a verified baseline for
the update precheck. If neither PowerPoint nor the disk file has changed, the
app can read the already-verified embedded picture without writing another full
temporary presentation. On the first open as well as subsequent checks, the app
can use an embedded PNG from the saved file or an earlier verified read as a
candidate, then export just the current target picture and require byte-for-byte
equality. This validation also works across new PowerPoint automation proxies;
a file path or a cache entry alone never establishes a match. Unsupported exports or differing bytes fall
back to a fresh presentation copy. Layout and crop checks remain in place.
Opening an exported DAT and drawing its spectrum defer raw-data processing and
SciPy signal imports until smoothing or differentiation is actually requested.
While editing a PowerPoint figure, automatic raw-source catalog inspection pauses
so it does not compete with drawing and export. **Select**, **Saved results**,
and explicit catalog refresh/rebuild still inspect sources when requested.
The English log reports both the PowerPoint update time and the total time from
clicking Save PNG + DAT to a successful picture update, including export and queues.

PowerPoint temporary copies and recovery files can use a per-computer folder:
set `DPTK_PPT_TEMP_DIR`, or set `temp_directory` in
`%LOCALAPPDATA%/DPTK/PowerPoint/settings.json` to an existing writable directory.
The environment variable takes precedence. Without a setting, the system temporary
folder is used. An unavailable configured folder produces an English error instead
of silently using another drive. Per-operation temporary folders are removed after use.

## Tools, logs and saving

**Tools** contains the run log and independent DRR Analysis/MCD Organizer entries. The older standalone DRR workspace remains at **Tools → Data Organization → Open DRR Analysis** for candidate inspection, history/comparison and peak-to-peak analysis; use the plot toolbar for the current map's Peak Analysis.

Successful saves report completion in the status bar and paths in **Log**, preserving bottom-panel visibility and scientific text. **Analysis results** remains for peak finding/fitting results. Log retains the latest 300 plain-text messages, including multiline entries. Scroll to the bottom to follow new messages; reading older retained text keeps position. Clear removes displayed and queued messages. Load/export timing details are documented in [Development](development.md).

**Data Maintenance** moves exported source CSVs only against a verified successful export. Optional cleanup removes verified temporary copies while keeping canonical originals; source/output changes invalidate its receipt. Source catalog refresh/rebuild and recent-folder controls remain available. See [Data and exports](data-and-exports.md) before maintaining experiment files.

For PNG/DAT widths, paired DRR products, collision handling, full numerical grids and metadata portability, follow [Data and exports](data-and-exports.md). **Help → Check for Updates...** checks for stable updates; installation remains under your control. [Home](../../README.md) links to Windows releases.

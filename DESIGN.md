# A1Bench — Brand & Interface Design System

## Domain & Audience

A desktop and mobile workbench (`A1Bench`) for Bambu Lab A1 mini owners who monitor hardware, tune print recipes, and validate experimental G-code before printing. The primary workflow is to observe the printer, compose a job, inspect its toolpath, and review the print request before dispatch.

## Reference Breakdowns

Offline reference study based on familiarity with these products and the local printer models and workflow. Live pages checked: 0 of 10. External screenshots and screenshot paths are unavailable because this design pass did not fetch external screenshots.

| Reference | Layout | Typography | Color | Spacing |
| --- | --- | --- | --- | --- |
| [Mainsail](https://docs.mainsail.xyz/) | Printer controls, camera and job file management sit in relocatable console panels. | Utility labels are subordinate to live values and control names. | Neutral panel surfaces distinguish control groups, with state conveyed by limited accents. | Compact inside panels, with wider gaps between tasks. |
| [Fluidd](https://docs.fluidd.xyz/) | The printer dashboard gives camera and temperature graph larger footprints than action controls. | Temperatures and dimensions read as aligned numeric series. | Status colors belong to the relevant control or graph series. | Headers and body actions sit within consistent shared insets. |
| [Prusa Connect](https://connect.prusa3d.com/) | Device state leads into printer detail, with files and actions grouped around the current job. | Printer name and active job are easier to scan than metadata. | Neutral surfaces support orange highlights and visibly different fault states. | Device-level information has more breathing room than detail lists. |
| [Bambu Studio](https://bambulab.com/en/download/studio) | A wide build plate sits beside narrow parameter and device sections. | Material labels, coordinates, and layer details favor compact, legible text. | Neutral workspaces keep green actions and toolpath colors legible. | Toolpath space remains wide while tools and control rows stay tight. |
| [Teenage Engineering](https://teenage.engineering/products/ep-133) | Physical controls are organized by function and position around larger readout surfaces. | Tight inscriptions and compact digits label adjacent controls. | Gray and cream chassis colors reserve orange for important functions. | Buttons and readouts form modular groups with repeatable boundaries. |
| [Braun Design](https://www.braunhousehold.com/) | On device controls, one dominant readout or dial anchors smaller, localized actions. | Plain sans labels and deliberate size changes keep information hierarchy even. | Warm neutral surfaces support sparse, functional marks. | Regular placement and visible margins keep dense controls legible. |
| [Linear](https://linear.app/) | A slim workspace rail leaves the main area available for a list and its details. | Short titles and compact secondary metadata share a strong baseline. | Neutral detail surfaces give state markers room to read. | Small gaps inside rows and wider gaps between groups create hierarchy. |
| [Vercel](https://vercel.com/) | A page-width bar and aligned detail panels distinguish page-level actions from inline controls. | Sans headings pair with monospace identifiers and code. | High-contrast neutrals support isolated status accents. | Aligned insets and thin rules define groups, with clearance around major sections. |
| [Raycast](https://www.raycast.com/) | A compact action list surfaces the current selection and available commands. | Action names lead, then adjacent key and state labels use quieter fixed-width text. | Graphite layers use small highlights for selection and input focus. | Short, consistent list rows are separated from the command region. |
| [Stripe Docs](https://docs.stripe.com/) | Explanations and code are readable side by side with a stable navigation column. | Prose and code are distinguishable by proportional and fixed-width families. | Background changes mark code areas, and syntax accents are local. | Long page sections use wider separation, while code and labels use compact line spacing. |

## Synthesized Design System

**Typography.** Space Grotesk for the wordmark, operational headlines, and large readings. IBM Plex Sans JP for form labels, navigation and Japanese copy. IBM Plex Mono for firmware, coordinates, G-code, IDs, and secondary readouts. Telemetry uses tabular numerals. Headings are 32–40 px desktop and 26–32 px mobile. Main controls and body text are 14 px. Compact telemetry stays at 11–12 px.

| Role | Precision Lab Light | Workshop Graphite Dark |
| --- | --- | --- |
| Page | `#F4F4F0` | `#111214` |
| Surface | `#FFFFFF` | `#181A1D` |
| Inset | `#EEEEE9` | `#202327` |
| Text | `#181816` | `#F2F2EE` |
| Muted text | `#606359` | `#A9ADA8` |
| Border | `#D6D7CE` | `#2E3236` |
| Control border | `#87897E` | `#5E6469` |
| Hardware primary accent | `#E05A00` | `#FF6B1A` |
| Active / safe signal | `#0F8A47` | `#22C55E` |
| Thermal / warning signal | `#C25E00` | `#F59E0B` |
| Stop / error signal | `#C81E1E` | `#EF4444` |

## Brand Mark & Logo System (Direction A — Cantilever Gantry Monogram)

- **Construction**: Grounded Z-pillar rising cleanly above a horizontal cantilever X-rail, with an inline rail-mounted toolhead carriage + tapered nozzle hovering above a single full-width active heated bench bar (`0px` sharp precision corners throughout).
- **Bare Mark vs. App Icon**: Horizontal UI and document lockups (`assets/logo-wordmark-light.svg`, `assets/logo-wordmark-dark.svg`) pair the unboxed bare mark directly at `1.0×` cap-height of `A1Bench` (using optically separated geometric `1` to prevent `A1` glyph collision) with no tagline subtitle. The rounded squircle wrapper (`#181816`, `rx=96/512`) is reserved strictly for OS favicons and PWA app icons (`assets/icon.svg`, `web/public/icon.svg`, `icon-192.png`, `icon-512.png`, `apple-touch-icon.png`).
- **Companion Studio Render**: `assets/logo-emblem.png` mirrors the exact open-cantilever Z-pillar, X-rail, inline carriage, and single signal-orange bead silhouette on a `#F4F4F0` studio plinth.
- **Minimum Size & Clear Space**: Bare mark remains legible down to `16 × 16 px`; maintain at least `1×` Z-pillar width clear space between mark and wordmark (`10–11 px` in lockup).

**Layout.** Use a 4 px base and steps of 4, 8, 12, 16, 20, 24, 32, 40, and 48 px. At 1024 px, fix a 224 px navigation rail and split the Monitor into a wide camera/phase column and narrower thermal/motion column. Composer and Recipes use similarly unequal work areas. At 375 px, stack panels in operational order under the sticky device strip, reserve space for the fixed navigation, and keep navigation and action hit targets at least 44 px tall.

**Components.** Use crisp 1 px borders, small corner radii, and at most 1–2 px of neutral elevation. Row dividers make temperature, motion, diagnostics, and file listings easy to scan. Use text and an icon or state mark together for connection and errors. Keep readings aligned with their units. Limit monospace uppercase to concise instrumentation labels. Use high-contrast focus outlines and short transitions that respect reduced motion. Keep wide code lines inside their own scroll region. Present approval in a modal that names the job, current mode, calibration, limits, and warnings.

## Comparison directions

- **Precision Lab Light** follows Braun and Mainsail. Use a warm outer surface and a crisp camera / telemetry split with readouts set in Space Grotesk.
- **Workshop Graphite Dark** follows Fluidd and Raycast. Center the work area in a dark chassis and put a monochrome instrumentation rail beside it. Use IBM Plex Mono more heavily for the leading readout.
- **Compact Pocket Console** follows Teenage Engineering. Stack a compact readout over broad control surfaces, with a four-button thumb zone and a Japanese-first heading in IBM Plex Sans JP. This is a comparison layout. The live app provides a responsive console in both themes.

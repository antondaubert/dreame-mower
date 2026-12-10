# 🏡 Dreame & MOVA Lawn Mower Integration for Home Assistant

[![GitHub Release](https://img.shields.io/github/v/release/antondaubert/dreame-mower?style=flat-square)](https://github.com/antondaubert/dreame-mower/releases)
[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg?style=flat-square)](https://hacs.xyz/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=flat-square)](https://opensource.org/licenses/MIT)

A Home Assistant integration for **Dreame** and **MOVA** robotic lawn mowers, with a live map card to mow, follow and set up the mower from a dashboard.

*If this integration saves you time, consider to [buy me a ☕](https://buymeacoffee.com/antondaubert).*

### Disclaimer
This is a **community-developed integration** for interoperability with Home Assistant. It is not affiliated with or supported by Dreame Technology or MOVA.

Provided "as-is" under the MIT License for personal, non-commercial use with devices you own. Use at your own risk.

## Features

- **Map card** - the active map drawn live: striped lawns, no-go areas, obstacles with their photos, and the mower with the lanes it has cut. Tap edges, zones or spot areas to mow just those.
- **Control** - start, pause, end and dock; mow the whole map, zones, edges or spot areas; go on from where an unfinished task stopped.
- **Work log** - past tasks with the area, the time, the battery each took per m² (marked when a task used more than like ones before it) and its course over the task, the mowing direction and turning each was mowed with, a map of the lanes each one mowed and the photos of the obstacles it met.
- **Mowing settings** - cutting height, mowing direction, edges and obstacle avoidance, per map or per zone.
- **Map editor** - no-go zones, ignore-obstacle and spot areas, maintenance points; rename, split and merge zones; rename, back up, restore and switch maps.
- **Mower settings** - rain protection, charging period, frost protection, Do Not Disturb, lights, anti-theft alarms, child lock, robot voice and more, each where the mower offers it.
- **Schedules** - the mower's own schedules of the active map, switched on and off.
- **Maintenance** - wear of the blades, the station brush and the mower, with resets; send the mower to a maintenance point.
- **Entities** - battery, state, current task, charging, progress (with the mower's position and heading as attributes), device codes, consumables, schedules and most mower settings as sensors, switches, selects and times, for automations. The mowing settings, and the mower settings that take more than a switch, such as Do Not Disturb, lights and robot voice, are changed with [actions](#actions).

## Installation

1. Ensure [HACS](https://hacs.xyz/) is installed.
2. In HACS, open ⋮ → **Custom repositories** and add `https://github.com/antondaubert/dreame-mower` as an **Integration**.
3. Install **Dreame Mower** and restart Home Assistant.
4. **Settings → Devices & Services → Add Integration → Dreame Mower**, and sign in with your Dreamehome or MOVAhome account.

## Map card

The card is registered as a dashboard resource automatically. Add it from the dashboard editor (**Add card → Dreame Mower Card**) or in YAML:

```yaml
type: custom:dreame-mower-card
entity: lawn_mower.your_mower
# optional
title: Garden        # a small caption above the state
theme: auto          # the map's colours: auto (a style's base, else Home Assistant), light or dark
style: <id>          # a style, see Styles below
show_header: true    # the status row with the state and the battery
show_controls: true  # what to mow and the start button
show_trail: true     # the lanes cut during a session
```

### Theming

The card follows your Home Assistant theme out of the box. Every colour can also be set per card, all optional and all taking any CSS colour (hex, `rgb()`, or a theme variable such as `var(--primary-color)`). The editor has a field and a colour picker for each of the `colors` below; an empty field shows the colour the theme gives.

```yaml
# the map
palette:
  background: "#020212"
  noGo: "#e0115f"
  working: "#00ffcc"
  trail: "#ffffff"
  trailOpacity: 0.8      # opacities, 0 to 1: stripeOpacity, trailOpacity,
  zoneFillOpacity: 0.22  # zoneFillOpacity, labelOpacity, lawnShade
# the rest of the card (tabs, buttons, lists, status colours)
colors:
  accent: "#00e1ff"    # accent, on_accent, text, muted, background, divider,
  success: "#00ffcc"   # success, warning, error, info
```

`palette` colour keys are `background`, `surface`, `text`, `zoneName`, `muted`, `stripe`, `pathOuter`, `pathInner`, `noGo`, `ignoreObstacles`, `spot`, `trail`, `working`, `brand`, `obstacle`, `mowerBody`, `mowerTop`, `mowerEdge`, `station`, `stationBody` and `edge`.

Palette colours are opaque: set the transparency of the stripes, the trail, the zone fills and the labels with their opacity keys. The settings page and the sheets paint your card background over an opaque base, so a translucent background does not let the map show through them.

### Styles

A style is a ready-made look: preset `colors` and `palette`, plus a few things colours alone can't do. Pick one with `style:` or in the editor; the card's own `colors` and `palette` still go over it, and `theme: light` or `dark` over its `base`. A style is a small JavaScript module. Those shipped with the integration live in `frontend/styles/`, one file each, and load by themselves. Your own goes in `/config/www/` and is added as a dashboard resource (JavaScript module):

```js
customElements.whenDefined("dreame-mower-card").then(() => {
  customElements.get("dreame-mower-card").registerStyle({
    id: "night",                 // what `style:` names: lowercase letters, digits, _ and -
    label: "Night",              // what the editor shows
    base: "dark",                // the built-in map palette it starts from
    colors: { accent: "#00e5ff" },
    palette: { background: "#080814", trailOpacity: 0.8 },
    zoneColors: ["#00e5ff", "#ff2bd6", "#00ffcc"],
    glow: 0.6,                   // 0 to 1: halos on active controls, the map's outlines and the trail
    buttons: "outlined",         // or "filled"
    font: "Rajdhani, sans-serif",
    css: ".style-night .primary { text-transform: uppercase; }",  // a stylesheet for the rest
  });
});
```

While a style is on, its `css` is added inside the card, and the card's `ha-card` carries the class `style-<id>`; starting each rule with that class keeps it ahead of the card's own. The stylesheet reaches into the card's own markup, which can change from one release to the next; whatever the other options cover is better set through them.

The card's tabs are **Mow** (the map and what to mow), **History** (the work log), **Schedules** and **Settings** (the mower's settings, the map editor and the maps). It fits a phone screen, so it works well on its own in a **panel** view. Dashboards whose resources are managed in YAML need it added by hand, as a JavaScript module at `/dreame_mower/dreame-mower-card.js`. The map's rotation is set in the integration's options.

## Actions

Besides the standard `lawn_mower` actions, the integration offers these, each targeting the mower entity. Their fields are described in **Developer tools → Actions**.

| Action | What it does |
|---|---|
| `start_all_area_mowing`, `start_zone_mowing`, `start_edge_mowing`, `start_spot_mowing` | Mow the whole map, or several zones, edges or spot areas in one run |
| `end_task`, `recharge`, `stop_returning` | End a task where the mower is, send it to charge keeping the task, or stop it on its way home |
| `select_map` | Make another map the active one (only while no task runs) |
| `set_mowing_settings`, `set_mowing_preference_mode` | Change the mowing settings of a map or a zone, or switch between map-wide and per-zone settings |
| `set_no_go_zone`, `set_ignore_obstacle_area`, `set_spot_area`, `set_maintenance_point`, `delete_map_item` | Draw, change or delete what lies on the map |
| `rename_zone`, `split_zone`, `merge_zones`, `rename_map`, `backup_map`, `restore_map`, `delete_map` | Change zones and maps |
| `go_to_maintenance_point`, `reset_consumable`, `find_robot`, `clear_error`, `ignore_obstacle`, `clear_rain_protection` | Drive to a maintenance point, start a consumable's count over, have the mower call out, clear an error and go on, forget an obstacle, clear reported rain |
| `set_do_not_disturb`, `set_low_speed_at_night`, `set_start_from_stop_point`, `set_light`, `set_human_presence_alert`, `set_robot_voice` | Change the mower settings that take more than a switch |

```yaml
action: dreame_mower.start_zone_mowing
target:
  entity_id: lawn_mower.your_mower
data:
  zone_ids: [1, 3]
```

Zone, contour and map IDs are in the mower entity's attributes once the map has been read; a spot area's ID is what `set_spot_area` answers with.

The current settings are attributes of the mower entity too, each named after the action that changes it and keyed like its fields: `do_not_disturb`, `low_speed_at_night`, `start_from_stop_point`, `light`, `human_presence_alert` and `robot_voice`, and `mowing_settings` for the active map, with its `mode` and, under `areas`, the map-wide settings as `"0"` and each zone that has its own under the zone's ID. So a template helper can show a setting and change it, e.g. a template number for the cutting height (in cm; up to 10 on models with the taller range):

```yaml
state: "{{ state_attr('lawn_mower.your_mower', 'mowing_settings')['areas']['0']['cutting_height'] }}"
min: 3
max: 7
step: 0.5
set_value:
  action: dreame_mower.set_mowing_settings
  target:
    entity_id: lawn_mower.your_mower
  data:
    cutting_height: "{{ value }}"
```

A setting shows up once it has been read from the mower, and a part of it that is not known is left out. Two values are only for reading: `robot_voice`'s `language`, which no action changes, and a light window's end of `24:00` (the end of the day), as the action takes times up to 23:59. These attributes, and the zones and contours, are not kept in the recorder's history.

To mow on a schedule kept in Home Assistant rather than on the mower, import the [schedule blueprint](blueprints/automation/antondaubert/dreame_mower_ha_schedule.yaml).

## Community & Support

- **Discussions**: Questions and ideas → [GitHub Discussions](https://github.com/antondaubert/dreame-mower/discussions)
- **Issues**: Bug reports and feature requests → [GitHub Issues](https://github.com/antondaubert/dreame-mower/issues)
- **Contributing**: see [CONTRIBUTING.md](CONTRIBUTING.md)

## License

This project is licensed under the **MIT License** - see the [LICENSE](LICENSE) file for details.

## Acknowledgments

This integration builds upon:

- [Benedikt Hübschen's](https://github.com/bhuebschen/dreame-mower) original mower integration
- Insights from [Tasshack's](https://github.com/Tasshack/dreame-vacuum) vacuum integration
- Testing and feedback by the Home Assistant community

*Happy mowing! 🌱*

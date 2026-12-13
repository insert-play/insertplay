# Platform icons

Icons of the platform badge (issue #108), one SVG per icon. `src/platform-model.ts` says which platform uses which icon, with which suffix ("2", "360"…) and height.

To replace an icon, put the new SVG here with the same name and run:

```sh
node scripts/platform-icons.mjs
```

It rewrites `src/platform-icons.ts`, which is what the plugin ships. The badge paints every icon in its own gray, so an SVG must be paths only, in one color: the script refuses circles, rectangles, groups with `transform` and other elements. The viewBox does not matter: the badge crops each icon to its drawing.

To add a platform: a row in `PLATFORMS` (`src/platform-model.ts`), an SVG here when no existing icon fits, the script, and the new value in [docs/card-format.md](../../docs/card-format.md).

The current icons come from [Simple Icons](https://simpleicons.org/) (CC0 1.0). The logos are trademarks of their owners, used only to say which platform a game is from.

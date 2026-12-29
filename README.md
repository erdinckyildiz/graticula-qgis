# Graticula for QGIS

A [QGIS](https://qgis.org) plugin: browse a [Graticula](https://graticula.com) server's services in the Browser panel, add
them to the map, publish a layer with its symbols and labels, and update a layer that is already on the server. It needs
QGIS 3.34 or later.

## Use

1. Download `graticula-<version>.zip` from [Releases](https://github.com/erdinckyildiz/graticula-qgis/releases). In QGIS,
   **Plugins > Manage and Install Plugins > Install from ZIP** and choose it.
2. In the **Browser** panel, right-click **Graticula** and choose **Sign In to a Server…**. Sign in with your browser, which
   also takes the accounts of an identity provider, or with a user name and password.
3. The server shows your content, your groups, the organization and the services directory. Double-click a service or a
   layer to add it, or drag a layer onto the map.
4. To publish, right-click a layer in the **Layers** panel: **Graticula > Publish to Graticula…**. Publishing runs in the
   background and you can cancel it in the task manager.
5. To change a layer that is on the server, right-click it in the Browser: **Update from a Map Layer…** writes features into
   it, and **Take the Symbols of a Map Layer…** gives it new symbols.
6. A layer that you added from the server can be restyled here and saved back: right-click it in the **Layers** panel,
   **Graticula > Save the Symbols to the Server**.

## Updating a layer

| What to do | What happens to the features on the server |
|---|---|
| Change those with the same key, and add the others | A feature with the same key value is changed, any other is added. Nothing is deleted. |
| Leave them, and only add | Every feature is added. |
| Delete all of them first | **All of them are deleted, with their attachments**, and the new ones are written. It cannot be undone. |

The service, its address, its sharing and its fields stay as they are. A field that the server's layer does not have is left
out, and the message names it.

## What to know

- Services that are not public open as they are, live, and their features can be edited in QGIS where the server allows it.
- The sign-in is in QGIS's authentication database. A project names only the entry there, so it holds no token. On another
  computer, layers that are not public need a sign-in of their own.
- A sign-in with a password ends when the server says so, after 12 hours as it ships; **Sign In Again…** in the server's
  menu brings its layers back. QGIS renews a sign-in with the browser by itself.
- Features are sent in WGS 84. A time is sent as a moment in UTC: one with no time zone is taken as this computer's.
- Single, categorized and graduated symbols are carried. A marker that is not a plain circle goes as a picture of itself.
  Rules, heatmaps, expressions and effects have no counterpart; what is left out is named in the message after publishing.
- Labels of one field are carried, with their font, colour, halo, side and scale range.
- A server's own map images can draw some class symbols more simply than QGIS does. **Log Messages > Graticula** says which.

Labels, dates and the browser sign-in need a server newer than v2.0.23. An older one still takes the data.

## Develop

```sh
python scripts/words.py      # texts that have no Turkish yet
python scripts/package.py    # dist/graticula-<version>.zip
"C:/Program Files/QGIS 3.44.15/bin/python-qgis-ltr.bat" -m unittest discover -s tests
```

To run it from the source, start QGIS with `QGIS_PLUGINPATH` set to this folder.

## Licence

MIT, in [LICENSE](LICENSE). The Graticula server has a licence of its own.

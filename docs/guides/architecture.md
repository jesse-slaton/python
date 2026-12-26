# How it fits together

## The repository

The tools share one set of checks, tool versions and settings. `tanium-common/` holds the
code that the tools for Tanium Deploy have in common.

```mermaid
flowchart TB
  ci(["Pull request"]) --> nox["noxfile.py<br>every check and test"]
  push(["git push"]) --> gate["scripts/pre-push-gate.sh<br>static checks only"]
  locks["Hash locks in<br>.github/ci-requirements/"] -->|tools| nox & gate
  config["pyproject.toml and<br>.pre-commit-config.yaml"] -->|settings| nox & gate
  nox & gate --> code
  subgraph code [Checked code]
    tui["packagemanager-tui/"]
    fetcher["update-catalog-fetcher/"]
    m365["m365-apps-packager/"]
    winget["winget-packager/"]
    common["tanium-common/"]
    rest["scripts/, tests/, docs/"]
  end
```

CI calls nox sessions, and the gate runs the same static checks through uv. Both
install the exact tool versions from the hash locks, which also include the
requirements of the two tools. The gate leaves the tests to CI, so it stays fast
enough to run on every push.

The tests in `tests/` cover the Package Manager TUI and the scripts; the Update
Catalog Fetcher has its own `tests/` folder.

## Package Manager TUI

A [Textual](https://textual.textualize.io/) app with four tabs. The widgets hold no
winget logic: they send messages to the app, and the app starts a Textual worker that
awaits the package managers, so the screen reacts while they run.

```mermaid
flowchart TB
  user([User]) --> tabs
  subgraph app [PackageManagerTUI]
    tabs["Tabs: Discover, Updates, Installed, Settings"]
    search["SearchBox"]
    table["PackageTable"]
    status["StatusBar"]
    handlers["Event handlers"]
    workers["Workers"]
    tabs --- search & table & status
    search -->|SearchSubmitted| handlers
    tabs -->|button pressed| handlers
    handlers -->|start| workers
    workers -->|packages| table
    workers -->|progress, result| status
  end
  workers -->|await| manager["WingetManager"] & gallery["PowerShellGallery"]
  manager -->|asyncio subprocess| winget[["winget"]]
  winget -->|text output| manager
  gallery -->|asyncio subprocess| powershell[["PowerShell"]]
  powershell -->|JSON lines| gallery
  manager & gallery -->|"Package objects"| workers
```

Each winget command is a child process that the app awaits, and its text output is
parsed into `Package` objects. PowerShell runs constant scripts that answer in JSON; names
and versions reach them as environment variables. A list asks both sources at the same
time and shows each one's packages when they arrive. The app scans for updates when it starts; the
**Installed** tab stays empty until **Refresh List** is chosen. Several selected packages are handled one
after the other, then the lists that were already filled are loaded again. Only one action runs at a time, and none starts while the list it would
use is loading.

`--update` never starts the app. It runs `Updater`, which looks for a newer GitHub
release, downloads its executable and checks the SHA-256 digest. It replaces the running
program only when that is the released executable, and deletes the old one at the next
start; from source it reports that it cannot update.

See the [API reference](https://jesse-slaton.github.io/python/reference/packagemanager-tui/)
for each class.

## Update Catalog Fetcher

One command goes from a KB number to a folder that is ready for Tanium Deploy.

```mermaid
flowchart TB
  args(["--kb, --os, --arch"]) --> find["UpdateCatalogClient<br>search the catalog, filter the results"]
  find <--> catalog[("Microsoft Update Catalog")]
  find --> any{"Any match?"}
  any -->|no| stop([Exit 1])
  any -->|yes| list["List the matches"]
  list -->|--list-only| done([Exit 0])
  list --> select["Take the first match,<br>or the one --select names"]
  select --> download["UpdateCatalogClient<br>get the links, download and check the files"]
  download <--> catalog
  download --> scripts["PowerShellScriptGenerator"]
  scripts --> metadata["MetadataGenerator"]
  subgraph package [Package folder]
    file["Update files"]
    wrappers["Install and remove scripts"]
    json["Tanium Deploy metadata"]
    readme["README"]
  end
  download --> file
  scripts --> wrappers
  metadata --> json & readme
```

Between the steps an update travels as one `WindowsUpdate` object. A KB number is checked
in two places, each time for an optional `KB` prefix and digits: the command line refuses
any other `--kb`, and the generators refuse any other number from the catalog before it
goes into a script, the metadata or the README. Other catalog text, such as the title, is
not checked. In the scripts it stands only in a comment that it cannot close.

See the [API reference](https://jesse-slaton.github.io/python/reference/update-catalog-fetcher/)
for each class.

## Winget Packager

One command goes from a package ID to a folder that is ready for Tanium Deploy.

```mermaid
flowchart TB
  args(["Package ID, --version, --arch, --scope"]) --> source["WingetSource or StoreSource<br>find the version, check each file's hash"]
  source <--> cdn[("winget's public source<br>or the Microsoft Store")]
  source --> manifest["parse_package<br>read the manifest, check its text"]
  manifest --> select["select_installer<br>the best one that fits"]
  select -->|--list-only| done([Exit 0])
  select --> dependencies["find_dependencies<br>what must be installed first, in order"]
  dependencies --> fetch["fetch_item<br>download, compare the SHA-256, look into MSIX files"]
  fetch <--> vendor[("The publisher's server")]
  fetch --> write["write_package"]
  subgraph package [Package folder]
    file["Installer and icon"]
    scripts["Install, update and remove scripts"]
    json["Tanium Deploy metadata"]
    readme["README"]
  end
  fetch --> file
  write --> scripts & json & readme
```

A manifest is untrusted text, so `parse_package` refuses IDs, versions and paths of an
unexpected form, and control characters everywhere. In the scripts every value is a quoted
PowerShell string. Two properties of `Software` recognize the software in both the scripts
and Tanium's rules: `name_pattern`, and `limits` for the versions. The limits come from the
number in the package's ID and from the other packages in winget's index with the same name.

See the [API reference](https://jesse-slaton.github.io/python/reference/winget-packager/)
for each class.

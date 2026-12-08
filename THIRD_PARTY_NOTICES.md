# Third-party notices

Solstice source code is licensed under GPL-2.0-or-later. The following components retain their own licenses and ownership. This notice is an inventory for development and release review, not legal advice.

## Windows-Use and execution dependencies

The lite executor pins `windows-use==0.8.1` and a reviewed dependency closure in `builder/executor/adapters/requirements-runtime.txt`.

- Windows-Use itself is published under the MIT License.
- `fuzzywuzzy` is published under GPLv2.
- `Levenshtein` / `python-Levenshtein` is published under GPL-2.0-or-later.
- Other Python packages in the lock retain the licenses declared by their upstream distributions.

A distributed binary must preserve the license texts and source-offer obligations that apply to every bundled dependency. `builder/release/build_executor.py` checks the pinned inventory and copies upstream license files from the verified environment; that runtime inventory is intentionally excluded from this source repository.

## DeepSeek Harness (DSH)

The standard-edition adapter calls a separately supplied DSH runtime. No DSH source or runtime binary is included in this repository. Review the exact upstream version's license, redistribution terms and bundled dependency notices before publishing a standard-edition binary.

## WebView2

The production packages use the Microsoft Edge WebView2 Runtime and the Microsoft.Web.WebView2 SDK.

- The SDK and runtime are Microsoft proprietary software and are not relicensed under GPL.
- Microsoft's redistributable runtime license and the upstream third-party browser notices must remain in every published package that contains WebView2.
- `builder/release/webview_runtime.py` verifies the pinned runtime inventory and copies `Microsoft-WebView2-Fixed-LICENSE.txt` and the project notice from the verified runtime source.
- WebView2 binaries and caches are excluded from this source repository.

## PyInstaller

Release builds use PyInstaller. PyInstaller is distributed under GPLv2-or-later with its special exception for bootloaders. The generated executable still needs the applicable notices for PyInstaller and for all bundled Python packages.

## Microsoft Visual C++ Runtime

V2.1 and later bundle `vcruntime140.dll` and `vcruntime140_1.dll` version 14.51.36247.0 for Windows x64 beside each frozen Python executable. These are Microsoft-signed binaries redistributed with the official CPython 3.14.7 Windows x64 installer.

`builder/release/vc_runtime.py` pins their sizes and SHA256 hashes, verifies the x64 architecture and `memcpy` export, and checks the actual loaded module paths during release smoke tests. The upstream Microsoft license terms are retained as `builder/release/licenses/Microsoft-VC-Runtime-LICENSE.rtf`. These components retain Microsoft's license and are not relicensed under GPL.

## .NET Framework and Windows components

The native shells are compiled with the .NET Framework compiler supplied by Windows and use Windows APIs and WinForms. These system components remain under Microsoft's terms and are not relicensed by this project.

## Assets and documents

Unless a file states otherwise, project UI copy, design material and documentation authored for Solstice are covered by the repository's GPL-2.0-or-later license. Third-party trademarks, screenshots, names and redistributed assets remain with their respective owners.

## Release checklist

Before publishing a binary release:

1. Build from the exact source commit recorded in the release.
2. Include or offer the complete corresponding source under GPL-2.0-or-later.
3. Preserve every third-party license and notice file copied from the verified runtime inventories.
4. Review DSH, Windows-Use and WebView2 terms for the exact distributed versions.
5. Confirm no API keys, private signing keys, user orders, session logs or local paths are included.

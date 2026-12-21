# Camry fork settings app

A small web app for iPhone (Safari > Share > Add to Home Screen) that reads `camry-settings.txt` from the
`camry-custom` branch and saves changes back to it as commits through the GitHub API.

Served by GitHub Pages from this `gh-pages` branch. The GitHub token is entered in the app and kept only in the
phone's storage for the app; it is sent only to api.github.com.

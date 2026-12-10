project = "Dev Workbench"
author = "FAST-HEP contributors"
root_doc = "index"

extensions = ["myst_parser", "sphinx_copybutton"]
exclude_patterns = ["_build"]
myst_heading_anchors = 3
nitpicky = True

html_theme = "pydata_sphinx_theme"
html_theme_options = {
    "github_url": "https://github.com/FAST-HEP/dev-workbench",
    "logo": {"text": project},
    "navbar_align": "left",
}

// ATS-friendly CV (tailor/CLAUDE.md §7).
// Single column; no tables, icons, images, skill bars, headers or footers.
// All text arrives as JSON in sys.inputs.data and is inserted as plain strings, never as markup,
// so #, *, _, $ and @ in a bullet print as themselves.

#let data = json(bytes(sys.inputs.at("data")))

#set document(title: data.name + " - CV", author: data.name)
#set page(
  paper: data.paper,
  margin: (x: data.margin_cm * 1cm, y: data.margin_cm * 1cm),
  header: none,
  footer: none,
)
#set text(
  font: data.fonts,
  size: data.size_pt * 1pt,
  lang: data.lang,
  hyphenate: false,
  ligatures: false,
)
#set par(justify: false, leading: 0.5em, spacing: 0.6em)
#set list(indent: 0.4em, body-indent: 0.5em, spacing: 0.45em)

#show heading.where(level: 1): it => block(below: 0.35em, text(size: 1.7em, weight: "bold", it.body))
#show heading.where(level: 2): it => block(above: 0.95em, below: 0.45em, {
  text(size: 1.12em, weight: "bold", it.body)
  v(-0.6em)
  line(length: 100%, stroke: 0.5pt)
})

#let plain(s) = [#s]

= #plain(data.name)

#if data.headline != "" [
  #text(size: 1.1em, weight: "bold", plain(data.headline))
]

#for line in data.contact [
  #plain(line) \
]

#if data.summary.len() > 0 [
  == #plain(data.headings.summary)
  #for line in data.summary [
    #plain(line)

  ]
]

#if data.skills.len() > 0 [
  == #plain(data.headings.skills)
  #for group in data.skills [
    #text(weight: "bold", plain(group.label + ":")) #plain(group.items) \
  ]
]

#if data.roles.len() > 0 [
  == #plain(data.headings.experience)
  #for role in data.roles [
    #block(above: 0.8em, below: 0.3em, breakable: false)[
      #text(weight: "bold", plain(role.title + " - " + role.company))
      #h(1fr)
      #plain(role.dates) \
      #text(style: "italic", plain(role.location))
    ]
    #if role.bullets.len() > 0 {
      list(..role.bullets.map(plain))
    }
  ]
]

#if data.projects.len() > 0 [
  == #plain(data.headings.projects)
  #for project in data.projects [
    #block(above: 0.7em, below: 0.3em, breakable: false)[
      #text(weight: "bold", plain(project.name))
      #if project.url != none [ #plain("- " + project.url) ]
    ]
    #list(..project.lines.map(plain))
  ]
]

#if data.education.len() > 0 [
  == #plain(data.headings.education)
  #for entry in data.education [
    #text(weight: "bold", plain(entry.degree + " - " + entry.school))
    #h(1fr)
    #plain(entry.dates) \
  ]
]

#if data.certifications.len() > 0 [
  == #plain(data.headings.certifications)
  #for cert in data.certifications [
    #plain(cert.name + " - " + cert.issuer)
    #h(1fr)
    #plain(cert.date) \
  ]
]

#if data.languages != "" [
  == #plain(data.headings.languages)
  #plain(data.languages)
]

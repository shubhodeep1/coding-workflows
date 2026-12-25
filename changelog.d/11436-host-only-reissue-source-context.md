<!-- changelog: changed -->
- When the conflict resolver hits a host-only conflict on a path in the PR's
  `files_touched` and re-issues the PR, the new issue now carries what the
  planner needs without network access: a `## Source` section naming the
  original issue, a link to its approved plan comment, the PR head branch and
  SHA (`Source branch: <branch> @ <sha>`) and the marker
  `<!-- ai:reissue-source:v1 pr= issue= branch= sha= plan_comment= -->`.
  When the original issue's author is an OWNER, MEMBER or COLLABORATOR, its
  body is also quoted under `## Original specification` (capped at 20,000
  characters, cut at a line end). HTML comment markers and @mentions in the
  quote are escaped, and the whole body stays under GitHub's size limit. The
  PR head branch is never deleted. Other re-issues are unchanged. Refs #11436.

"""GraphQL documents sent to Suwayomi.

Written against ``schema.graphql`` (introspected from the pinned server
version). ``tests/unit/test_suwayomi_queries.py`` validates every document in
``ALL`` against that schema, so a server upgrade that breaks one fails CI.
"""

from __future__ import annotations

EXTENSION_FIELDS = """
fragment ExtensionFields on ExtensionType {
  pkgName
  name
  lang
  versionName
  iconUrl
  isInstalled
  hasUpdate
  isObsolete
  contentWarning
  storeIndexUrl
}
"""

ABOUT = """
query About {
  aboutServer { name version buildType }
}
"""

GET_FLARESOLVERR = """
query FlareSolverrSettings {
  settings { flareSolverrEnabled flareSolverrUrl downloadAsCbz }
}
"""

SET_SETTINGS = """
mutation SetSettings($settings: PartialSettingsTypeInput!) {
  setSettings(input: { settings: $settings }) {
    settings { flareSolverrEnabled flareSolverrUrl downloadAsCbz }
  }
}
"""

LIST_EXTENSION_STORES = """
query ExtensionStores {
  extensionStores { nodes { indexUrl name } }
}
"""

ADD_EXTENSION_STORE = """
mutation AddExtensionStore($indexUrl: String!) {
  addExtensionStore(input: { indexUrl: $indexUrl }) {
    extensionStore { indexUrl name }
  }
}
"""

REMOVE_EXTENSION_STORE = """
mutation RemoveExtensionStore($indexUrl: String!) {
  removeExtensionStore(input: { indexUrl: $indexUrl }) { clientMutationId }
}
"""

FETCH_EXTENSIONS = (
    """
mutation FetchExtensions {
  fetchExtensions(input: {}) {
    extensions { ...ExtensionFields }
  }
}
"""
    + EXTENSION_FIELDS
)

LIST_EXTENSIONS = (
    """
query Extensions {
  extensions { nodes { ...ExtensionFields } }
}
"""
    + EXTENSION_FIELDS
)

UPDATE_EXTENSION = (
    """
mutation UpdateExtension($pkgName: String!, $patch: UpdateExtensionPatchInput!) {
  updateExtension(input: { id: $pkgName, patch: $patch }) {
    extension { ...ExtensionFields }
  }
}
"""
    + EXTENSION_FIELDS
)

SOURCE_FIELDS = """
fragment SourceFields on SourceType {
  id
  name
  displayName
  lang
  iconUrl
  contentWarning
}
"""

LIST_SOURCES = (
    """
query Sources {
  sources { nodes { ...SourceFields } }
}
"""
    + SOURCE_FIELDS
)

SEARCH_SOURCE = """
mutation SearchSource($source: LongString!, $query: String!, $page: Int!) {
  fetchSourceManga(input: {source: $source, type: SEARCH, query: $query, page: $page}) {
    hasNextPage
    mangas { id title thumbnailUrl sourceId url }
  }
}
"""

MANGA_FIELDS = """
fragment MangaFields on MangaType {
  id
  title
  author
  artist
  description
  status
  thumbnailUrl
  initialized
  sourceId
  url
  source { ...SourceFields }
}
"""

CHAPTER_FIELDS = """
fragment ChapterFields on ChapterType {
  id
  name
  chapterNumber
  scanlator
  uploadDate
  isDownloaded
}
"""

GET_MANGA = (
    """
query Manga($id: Int!) {
  manga(id: $id) {
    ...MangaFields
    chapters { nodes { ...ChapterFields } }
  }
}
"""
    + MANGA_FIELDS
    + CHAPTER_FIELDS
    + SOURCE_FIELDS
)

# Replaces the deprecated fetchManga/fetchChapters mutations.
FETCH_MANGA = (
    """
mutation FetchManga($id: Int!) {
  fetchMangaAndChapters(input: {id: $id, fetchManga: true, fetchChapters: true}) {
    manga { ...MangaFields }
    chapters { ...ChapterFields }
  }
}
"""
    + MANGA_FIELDS
    + CHAPTER_FIELDS
    + SOURCE_FIELDS
)

ENQUEUE_DOWNLOADS = """
mutation EnqueueDownloads($ids: [Int!]!) {
  enqueueChapterDownloads(input: {ids: $ids}) { downloadStatus { state } }
}
"""

DEQUEUE_DOWNLOADS = """
mutation DequeueDownloads($ids: [Int!]!) {
  dequeueChapterDownloads(input: {ids: $ids}) { downloadStatus { state } }
}
"""

START_DOWNLOADER = """
mutation StartDownloader {
  startDownloader(input: {}) { downloadStatus { state } }
}
"""

# Removes the CBZ files of downloaded chapters (kamome keeps nothing on disk).
DELETE_DOWNLOADED_CHAPTERS = """
mutation DeleteDownloadedChapters($ids: [Int!]!) {
  deleteDownloadedChapters(input: {ids: $ids}) { chapters { id } }
}
"""

# A manga already in Suwayomi's database, found by its source and its URL
# there (what stays true when Suwayomi's own ids change).
FIND_MANGA = """
query FindManga($source: LongString!, $url: String!) {
  mangas(filter: {sourceId: {equalTo: $source}, url: {equalTo: $url}}) { nodes { id } }
}
"""

DOWNLOAD_STATE = """
query DownloadState($ids: [Int!]!) {
  chapters(filter: {id: {in: $ids}}) { nodes { id isDownloaded } }
  downloadStatus {
    state
    queue { state progress tries chapter { id } }
  }
}
"""

ALL: dict[str, str] = {
    "ABOUT": ABOUT,
    "GET_FLARESOLVERR": GET_FLARESOLVERR,
    "SET_SETTINGS": SET_SETTINGS,
    "LIST_EXTENSION_STORES": LIST_EXTENSION_STORES,
    "ADD_EXTENSION_STORE": ADD_EXTENSION_STORE,
    "REMOVE_EXTENSION_STORE": REMOVE_EXTENSION_STORE,
    "FETCH_EXTENSIONS": FETCH_EXTENSIONS,
    "LIST_EXTENSIONS": LIST_EXTENSIONS,
    "UPDATE_EXTENSION": UPDATE_EXTENSION,
    "LIST_SOURCES": LIST_SOURCES,
    "SEARCH_SOURCE": SEARCH_SOURCE,
    "GET_MANGA": GET_MANGA,
    "FETCH_MANGA": FETCH_MANGA,
    "ENQUEUE_DOWNLOADS": ENQUEUE_DOWNLOADS,
    "DEQUEUE_DOWNLOADS": DEQUEUE_DOWNLOADS,
    "START_DOWNLOADER": START_DOWNLOADER,
    "DELETE_DOWNLOADED_CHAPTERS": DELETE_DOWNLOADED_CHAPTERS,
    "FIND_MANGA": FIND_MANGA,
    "DOWNLOAD_STATE": DOWNLOAD_STATE,
}

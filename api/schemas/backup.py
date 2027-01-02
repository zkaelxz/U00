"""
api/schemas/backup.py -- request/response models for the automatic backup
routes (api/routers/backup_routes.py, as redefined
2026-09-29). The only path on any model is `folder`, the backup folder the
owner typed themselves (every route here is local_only). Backup copies are
named by file name only; a name sent back is matched against the backup
folder's own listing, never used as a path.
"""

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

__all__ = ["BackupFrequency", "SnapshotKind", "SnapshotCopy", "AutoBackupSettings", "AutoBackupSettingsUpdate", "KeepPreview", "SnapshotCopyBrief",
           "BackupNowRequest", "BackupJobStarted", "SnapshotInfo", "SnapshotDrama", "SnapshotDramaList",
           "RestoreDramaRequest", "RestoreDramaDone", "DeleteSnapshotRequest", "DeleteSnapshotDone",
           "BackupFileDrama", "BackupFileDramaList", "ImportedDrama", "ImportDramasDone"]

BackupFrequency = Literal["daily", "weekly", "monthly"]
SnapshotKind = Literal["db-only", "full"]


class SnapshotCopy(BaseModel):
    name: str
    created_at: Optional[str] = None
    size: int
    kind: Optional[SnapshotKind] = None
    drama_count: Optional[int] = None
    readable: bool
    kept_as: Optional[Literal["daily", "weekly", "newest", "update", "sources", "files"]] = Field(
        None, description="Why the rotation keeps this copy: its daily or weekly slot; "
                          "\"sources\": later copies left a damaged sources.db out, so it stays "
                          "until the owner deletes it; \"files\": it holds media or novel text "
                          "that newer copies lack.")
    managed: bool = Field(True, description="Made by this library (or, in its own default "
                                            "folder, before copies were tagged). Only managed "
                                            "copies are rotated or deleted by 'delete all'.")
    sequence: Optional[int] = Field(None, description="This library's copy number; the highest "
                                                      "is the newest.")
    sources_left_out: bool = Field(False, description="sources.db was damaged when this copy "
                                                      "was made, so the copy has none.")


class SnapshotCopyBrief(BaseModel):
    name: str
    created_at: str
    size: int


class AutoBackupSettings(BaseModel):
    enabled: bool
    frequency: BackupFrequency
    include_media: bool
    folder: str = Field(description='"" = the library\'s own backups folder.')
    keep_copies: int = Field(0, description="The owner's limit on how many copies are kept "
                                            "(2 to 30); 0 = the standard rule of 7 daily and "
                                            "4 weekly.")
    folder_problem: Optional[str] = Field(None, description="Why the chosen folder can't be used "
                                                            "now (it still is the setting); no "
                                                            "copy is made until it is fixed.")
    frequencies: List[str]
    last_run_at: Optional[str] = None
    last_attempt_at: Optional[str] = None
    last_error: Optional[str] = None
    last_note: Optional[str] = Field(None, description="A note on the last successful run (a "
                                                       "damaged sources.db left out, novel text "
                                                       "that could not be read).")
    last_media_run_at: Optional[str] = Field(None, description="The last run with media that "
                                                               "reached all of the library's "
                                                               "folders.")
    media_note: Optional[str] = Field(None, description="What the last copy with media lacks; it "
                                                        "may name titles.")
    next_run_at: Optional[str] = None
    running: bool
    same_drive_as_library: bool = Field(description="The copies share a drive with the library, "
                                                    "so one drive failure loses both.")
    problem: Optional[Literal["folder", "failing", "stale", "files_missing", "same_drive", "off"]] = Field(
        None, description="Why the owner should look: the chosen folder can't be used "
                          "(folder_problem), the last run failed, no run that counts for a long "
                          "while, the last copies lack many of the library's files "
                          "(media_note, last_note), or (until dismissed, once the library has a "
                          "few titles) the copies share the library's drive, or backups are off "
                          "and the newest copy is over 7 days old (or there is none).")
    copies: List[SnapshotCopy] = Field(default_factory=list, description="Newest first.")


class AutoBackupSettingsUpdate(BaseModel):
    """Fields left out are unchanged. folder "" = the default folder."""
    model_config = ConfigDict(extra="forbid")
    enabled: Optional[StrictBool] = None
    frequency: Optional[BackupFrequency] = None
    include_media: Optional[StrictBool] = None
    folder: Optional[str] = Field(None, max_length=1024)
    keep_copies: Optional[StrictInt] = Field(None, ge=0, le=30, description="0 = the standard rule.")
    confirm_delete: StrictBool = Field(False, description="Required when the new limit deletes "
                                                          "copies at the next backup.")


class KeepPreview(BaseModel):
    keep_copies: int
    would_delete: List[SnapshotCopyBrief]


class BackupNowRequest(BaseModel):
    """include_media left out = the setting. replace is accepted from older
    clients and ignored: each backup adds a new copy and old copies rotate
    out."""
    model_config = ConfigDict(extra="forbid")
    replace: StrictBool = False
    include_media: Optional[StrictBool] = None


class BackupJobStarted(BaseModel):
    job_id: str


class SnapshotInfo(BaseModel):
    exists: bool
    readable: Optional[bool] = None
    choose_copy: Optional[bool] = Field(None, description="true = the newest copy can't be told "
                                                          "for sure; a restore must name one.")
    default_copy: Optional[str] = Field(None, description="The copy a restore uses when none is "
                                                          "named.")
    created_at: Optional[str] = None
    kind: Optional[SnapshotKind] = None
    size: Optional[int] = None
    app_version: Optional[str] = None
    drama_count: Optional[int] = None
    sources_left_out: Optional[bool] = Field(None, description="The default copy has no "
                                                               "sources.db (it was damaged). A "
                                                               "title restore doesn't need it.")
    copies: List[SnapshotCopy] = Field(default_factory=list, description="Newest first.")


class SnapshotDrama(BaseModel):
    id: int
    title: str
    media_type: str
    line_count: int
    exists_now: bool = Field(description="The id is in use now, so a restore makes a new "
                                         "drama titled \"... (restored <date>)\".")


class SnapshotDramaList(BaseModel):
    name: str
    created_at: Optional[str] = None
    kind: SnapshotKind
    dramas: List[SnapshotDrama]


class RestoreDramaRequest(BaseModel):
    """drama_id is the drama's id inside the copy. Needs confirm=true
    and confirm_text "RESTORE"."""
    model_config = ConfigDict(extra="forbid")
    drama_id: StrictInt = Field(..., ge=1, le=2**31 - 1)
    confirm: StrictBool = False
    confirm_text: str = Field("", max_length=32)
    snapshot: Optional[str] = Field(None, min_length=1, max_length=64,
                                    description="A copy's name from the copies list; left "
                                                "out = default_copy (409 choose_copy when "
                                                "there is none).")


class RestoreDramaDone(BaseModel):
    drama_id: int
    restored_as_new: bool
    title: str
    media_restored: bool
    snapshot: str = Field(description="The name of the copy the drama came from.")
    snapshot_kind: SnapshotKind
    series: Literal["none", "linked", "recreated", "dropped_private"] = Field(
        description="linked: back in its series; recreated: its series was gone and came back "
                    "from the snapshot; dropped_private: its series has since been made private "
                    "by someone else, so the drama came back with no series.")
    owners_reassigned: int = Field(0, description="How many of the title and a recreated series "
                                                  "went to the live account with the same email, "
                                                  "or to the PC owner where there was none.")
    copy_has_accounts: bool = Field(True, description="false: the copy holds no accounts, so "
                                                      "every owner became the PC owner.")
    counts: Dict[str, int]
    skipped_tables: List[str]


class DeleteSnapshotRequest(BaseModel):
    """Needs confirm=true and confirm_text "DELETE", and exactly one of
    snapshot (the copy to delete) or all=true (every managed copy). An
    unmanaged copy is deleted only with include_unmanaged=true."""
    model_config = ConfigDict(extra="forbid")
    confirm: StrictBool = False
    confirm_text: str = Field("", max_length=32)
    snapshot: Optional[str] = Field(None, min_length=1, max_length=64,
                                    description="A copy's name from the copies list.")
    all: StrictBool = Field(False, description="true = delete every managed copy (no "
                                               "snapshot).")
    include_unmanaged: StrictBool = Field(False, description="true = also copies this library "
                                                             "doesn't manage.")


class DeleteSnapshotDone(BaseModel):
    deleted: bool
    count: int = 0
    kept_unmanaged: int = Field(0, description="Unmanaged copies left in place by 'delete all'.")


# -- import from a backup file ------------------------------------------------

class BackupFileDrama(BaseModel):
    id: int = Field(description="The drama's id inside the file.")
    title: str
    media_type: str
    line_count: int
    has_media: bool


class BackupFileDramaList(BaseModel):
    kind: Literal["zip", "database"]
    media_available: bool
    schema_differs: bool = Field(description="The file has columns this version doesn't know; "
                                             "they are ignored.")
    voice_bank_entries: int = Field(0, description="Voice bank entries whose clip the file "
                                                   "holds (none in a database-only file).")
    settings_available: bool = False
    dramas: List[BackupFileDrama]


class ImportedDrama(BaseModel):
    source_id: int
    drama_id: int
    title: str
    media_imported: bool


class ImportDramasDone(BaseModel):
    imported: List[ImportedDrama]
    series_created: int
    series_joined: int = 0
    media_imported: int
    voice_bank_imported: int = 0
    settings_imported: int = 0
    notes: List[str] = []
    counts: Dict[str, int]

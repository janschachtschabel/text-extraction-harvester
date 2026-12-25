"""A new metadata set from files: one of ours, or the schemas of the schemata editor.

The ZIP file of that editor has several versions. It waits on the disk until the user has chosen
one of them; with only one there is nothing to choose.
"""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import UserView
from harvester.metadata.errors import DefinitionError, MetadataFileError
from harvester.metadata.schema_files import Archive, Choice, Imported, convert
from harvester.metadata.service import SetFile, open_files, read_set
from harvester.sources.errors import FileError
from harvester.ui.forms import Form, Problem, SentForm, SentUploads, Upload
from harvester.ui.i18n import translate
from harvester.ui.metadata_words import file_problem, metadata_of, sentences
from harvester.ui.routes_sets import new_page
from harvester.ui.session import CurrentUser, language_of, see_other
from harvester.ui.set_reports import Reports
from harvester.ui.templating import render
from harvester.ui.uploads import KeptFile, Uploads

router = APIRouter()


def _kept(request: Request) -> KeptFile:
    kept: KeptFile = request.app.state.kept_file
    return kept


@dataclass(frozen=True)
class _Versions:
    """The choices in a ZIP file, which waits."""

    choices: Sequence[Choice]
    token: str


@router.post("/metadata/upload")
def import_set(request: Request, user: CurrentUser, upload: SentUploads) -> Response:
    if not upload.files:
        text = translate(language_of(request), "metadata_file.missing")
        return new_page(request, Form(), Problem(422, text, "file"))
    try:
        found = _read(request, user, upload)
        if isinstance(found, SetFile):
            set_id = metadata_of(request).import_set(found, user.id)
            return see_other(f"/metadata/sets/{set_id}?note=imported")
        if isinstance(found, _Versions):
            return _choice_page(request, found)
        return _take(request, user, found)
    except FileError:
        text = translate(language_of(request), "error.507.text")
        return new_page(request, Form(), Problem(507, text, "file"))
    except (MetadataFileError, DefinitionError) as error:
        return _refused(request, error)


def _read(request: Request, user: UserView, upload: Upload) -> SetFile | _Versions | Imported:
    """One upload at a time, but nobody waits for the database meanwhile: its writers may take
    long."""
    uploads: Uploads = request.app.state.uploads
    with uploads.reading:
        files = upload.contents()
        found = open_files(files)
        if isinstance(found, bytes):
            return read_set(found)
        with _of_schemas():
            if not isinstance(found, Archive):
                return convert(found)
            if len(found.choices) == 1:
                return _chosen(found, found.choices[0])
        return _Versions(found.choices, _kept(request).keep(user.id, files[0][1]))


class _SchemaError(DefinitionError):
    """Mistakes of a schema: nobody can compare it with a file of ours."""


@contextmanager
def _of_schemas() -> Iterator[None]:
    try:
        yield
    except DefinitionError as error:
        raise _SchemaError(error.problems) from None


def _refused(request: Request, error: MetadataFileError | DefinitionError) -> Response:
    if isinstance(error, _SchemaError):
        text = sentences(language_of(request), error.problems)
        return new_page(request, Form(), Problem(422, text, "file"))
    return new_page(request, Form(), file_problem(request, error))


def _chosen(archive: Archive, choice: Choice) -> Imported:
    return convert(archive.schemas(choice), choice)


def _take(request: Request, user: UserView, new: Imported) -> Response:
    with _of_schemas():
        set_id = metadata_of(request).import_schemas(new, user.id)
    reports: Reports = request.app.state.set_reports
    reports.keep(set_id, new.left)
    return see_other(f"/metadata/sets/{set_id}?note=taken")


def _choice_page(request: Request, versions: _Versions, problem: Problem | None = None) -> Response:
    language = language_of(request)
    options = []
    for one in versions.choices:
        words = {"name": one.name, "version": one.version}
        name = translate(language, "set_import.version", **words) if one.version else one.name
        shown = ", ".join(file.removesuffix(".json") for file in one.files)
        options.append((one.key, name, shown))
    return render(
        request,
        "set_import.html",
        options=options,
        token=versions.token,
        problem=problem,
        return_to="/metadata/new",
    )


@router.post("/metadata/import")
def take_version(request: Request, user: CurrentUser, form: SentForm) -> Response:
    """One version out of the ZIP file that waits."""
    language, token = language_of(request), form["token"]
    try:
        found = _version(request, user, token, form["version"])
        if isinstance(found, _Versions):
            text = translate(language, "set_import.choose")
            return _choice_page(request, found, Problem(422, text))
        if found is not None:
            return _take(request, user, found)
    except (MetadataFileError, DefinitionError) as error:
        return _refused(request, error)
    text = translate(language, "set_import.gone")
    return new_page(request, Form(), Problem(409, text, "file"))


def _version(
    request: Request, user: UserView, token: str, version: str
) -> Imported | _Versions | None:
    """None if the file is gone; all versions if it does not have this one."""
    uploads: Uploads = request.app.state.uploads
    with uploads.reading:
        content = _kept(request).read(user.id, token)
        if content is None:
            return None
        archive = open_files([("", content)])
        assert isinstance(archive, Archive)  # noqa: S101 - nothing else is kept
        choice = next((one for one in archive.choices if one.key == version), None)
        if choice is None:
            return _Versions(archive.choices, token)
        with _of_schemas():
            return _chosen(archive, choice)

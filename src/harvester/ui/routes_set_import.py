"""A new metadata set from files: one of ours, or the schemas of the schemata editor.

The ZIP file of that editor has several versions. It waits on the disk until the user has chosen
one of them; with only one there is nothing to choose.
"""

from fastapi import APIRouter
from starlette.requests import Request
from starlette.responses import Response

from harvester.accounts.service import UserView
from harvester.metadata.errors import DefinitionError, MetadataFileError
from harvester.metadata.schema_files import Archive, Choice, Imported, convert
from harvester.metadata.service import open_files
from harvester.sources.errors import FileError
from harvester.ui.forms import Form, Problem, SentForm, SentUploads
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


def _refused(request: Request, error: MetadataFileError | DefinitionError) -> Response:
    return new_page(request, Form(), file_problem(request, error))


@router.post("/metadata/upload")
def import_set(request: Request, user: CurrentUser, upload: SentUploads) -> Response:
    if not upload.files:
        text = translate(language_of(request), "metadata_file.missing")
        return new_page(request, Form(), Problem(422, text, "file"))
    uploads: Uploads = request.app.state.uploads
    with uploads.reading:
        files = upload.contents()
        try:
            found = open_files(files)
            if isinstance(found, bytes):
                set_id = metadata_of(request).import_file(found, user.id)
                return see_other(f"/metadata/sets/{set_id}?note=imported")
            if isinstance(found, Archive) and len(found.choices) > 1:
                token = _kept(request).keep(user.id, files[0][1])
                return _choice_page(request, found, token)
        except FileError:
            text = translate(language_of(request), "error.507.text")
            return new_page(request, Form(), Problem(507, text, "file"))
        except (MetadataFileError, DefinitionError) as error:
            return _refused(request, error)
        try:
            new = _chosen(found, found.choices[0]) if isinstance(found, Archive) else convert(found)
            return _take(request, user, new)
        except (MetadataFileError, DefinitionError) as error:
            return _schema_refused(request, error)


def _schema_refused(request: Request, error: MetadataFileError | DefinitionError) -> Response:
    """Without the advice to compare the file with one of ours."""
    if isinstance(error, MetadataFileError):
        return _refused(request, error)
    text = sentences(language_of(request), error.problems)
    return new_page(request, Form(), Problem(422, text, "file"))


def _chosen(archive: Archive, choice: Choice) -> Imported:
    return convert(archive.schemas(choice), choice)


def _take(request: Request, user: UserView, new: Imported) -> Response:
    set_id = metadata_of(request).import_schemas(new, user.id)
    reports: Reports = request.app.state.set_reports
    reports.keep(set_id, new.left)
    return see_other(f"/metadata/sets/{set_id}?note=taken")


def _choice_page(
    request: Request, archive: Archive, token: str, problem: Problem | None = None
) -> Response:
    language = language_of(request)
    options = []
    for one in archive.choices:
        words = {"name": one.name, "version": one.version}
        name = translate(language, "set_import.version", **words) if one.version else one.name
        shown = ", ".join(file.removesuffix(".json") for file in one.files)
        options.append((one.key, name, shown))
    return render(
        request,
        "set_import.html",
        options=options,
        token=token,
        problem=problem,
        return_to="/metadata/new",
    )


@router.post("/metadata/import")
def take_version(request: Request, user: CurrentUser, form: SentForm) -> Response:
    """One version out of the ZIP file that waits."""
    language, token = language_of(request), form["token"]
    uploads: Uploads = request.app.state.uploads
    with uploads.reading:
        content = _kept(request).read(user.id, token)
        if content is None:
            text = translate(language, "set_import.gone")
            return new_page(request, Form(), Problem(409, text, "file"))
        try:
            archive = open_files([("", content)])
            assert isinstance(archive, Archive)  # noqa: S101 - nothing else is kept
            choice = next((one for one in archive.choices if one.key == form["version"]), None)
            if choice is None:
                text = translate(language, "set_import.choose")
                return _choice_page(request, archive, token, Problem(422, text))
            answer = _take(request, user, _chosen(archive, choice))
        except (MetadataFileError, DefinitionError) as error:
            return _schema_refused(request, error)
    return answer

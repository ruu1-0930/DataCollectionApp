"""Bounded data reads and short-lived, opaque download grants."""
from flask import Blueprint, Response, g, request
from sqlalchemy.exc import SQLAlchemyError
from access import AccessError
from api.collection import _body
from services.collection_ingest import CollectionError, exact
from services import batch_export, data_export as service
from utils import token_required

data_export_bp = Blueprint('data_export', __name__, url_prefix='/v2/data-exports')


def _reply(call):
    try:
        value, status = call(), 200
    except AccessError as exc:
        value, status = {'error': {'code': exc.code}}, exc.status_code
    except CollectionError as exc:
        value, status = {'error': {'code': 'invalid_request'}}, exc.status
    except SQLAlchemyError:
        value, status = {'error': {'code':'export_storage_unavailable'}}, 503
    return Response(service.encoded(value), status=status, mimetype='application/json',
                    headers={'Cache-Control':'no-store'})


@data_export_bp.post('')
@token_required('data.manage')
def create():
    return _reply(lambda: service.create_export_inventory(g.account_context, _body()))


@data_export_bp.get('/<export_id>')
@token_required('data.manage')
def status(export_id):
    def run():
        if request.args or request.content_length:
            raise CollectionError()
        return service.export_status(g.account_context,export_id)
    return _reply(run)


@data_export_bp.post('/<export_id>/validate')
@token_required('data.manage')
def validate(export_id):
    def run():
        exact(_body(), ())
        return service.export_status(g.account_context,export_id,validate=True)
    return _reply(run)


@data_export_bp.post('/<export_id>/finish')
@token_required('data.manage')
def finish(export_id):
    def run():
        data = _body()
        exact(data, ('state',))
        return service.finish_export(g.account_context,export_id,data['state'])
    return _reply(run)


@data_export_bp.post('/<export_id>/pages')
@token_required('data.manage')
def page(export_id):
    def run():
        data = _body()
        exact(data, ('kind','cursor','limit','max_bytes','record_id'))
        if not isinstance(data['kind'],str) or data['record_id'] is not None and not isinstance(data['record_id'],str):
            raise CollectionError()
        return service.read_export_page(g.account_context,export_id,**data)
    return _reply(run)


@data_export_bp.post('/<export_id>/download-grants')
@token_required('data.manage')
def grant(export_id):
    def run():
        exact(_body(), ())
        return service.issue_grant(g.account_context,export_id)
    return _reply(run)


@data_export_bp.post('/<export_id>/redeem')
def redeem(export_id):
    def run():
        data = _body()
        exact(data, ('grant',))
        return service.redeem_grant(export_id,data['grant'])
    return _reply(run)


@data_export_bp.post('/batches')
@token_required('data.manage')
def create_batch():
    return _reply(lambda: batch_export.create(g.account_context, _body()))


def _batch_page_param(name, default, minimum, maximum):
    values = request.args.getlist(name)
    if not values:
        return default
    raw = values[0]
    if len(values) != 1 or len(raw) > 9 or not raw.isascii() or not raw.isdigit():
        raise CollectionError()
    value = int(raw)
    if not minimum <= value <= maximum:
        raise CollectionError()
    return value


@data_export_bp.get('/batches')
@token_required('data.manage')
def list_batches():
    def run():
        if request.content_length or set(request.args) - {'limit', 'offset'}:
            raise CollectionError()
        return batch_export.list_batches(g.account_context, _batch_page_param('limit', 20, 1, 50),
                                         _batch_page_param('offset', 0, 0, 999_999_999))
    return _reply(run)


@data_export_bp.get('/batches/<batch_id>')
@token_required('data.manage')
def batch_status(batch_id):
    def run():
        if request.args or request.content_length:
            raise CollectionError()
        return batch_export.status(g.account_context, batch_id)
    return _reply(run)


@data_export_bp.post('/batches/<batch_id>/members/<export_id>/finish')
@token_required('data.manage')
def finish_batch_member(batch_id, export_id):
    def run():
        data = _body()
        exact(data, ('attempt', 'state', 'error_code'))
        return batch_export.finish_member(g.account_context, batch_id, export_id, **data)
    return _reply(run)


@data_export_bp.post('/batches/<batch_id>/finish')
@token_required('data.manage')
def finish_batch(batch_id):
    def run():
        data = _body()
        exact(data, ('attempt', 'state'))
        return batch_export.finish(g.account_context, batch_id, **data)
    return _reply(run)


@data_export_bp.post('/batches/<batch_id>/retry')
@token_required('data.manage')
def retry_batch(batch_id):
    def run():
        data = _body()
        exact(data, ('attempt',))
        return batch_export.retry(g.account_context, batch_id, **data)
    return _reply(run)


@data_export_bp.post('/batches/<batch_id>/download-grants')
@token_required('data.manage')
def grant_batch(batch_id):
    def run():
        exact(_body(), ())
        return batch_export.issue_grant(g.account_context, batch_id)
    return _reply(run)


@data_export_bp.post('/batches/<batch_id>/redeem')
def redeem_batch(batch_id):
    def run():
        data = _body()
        exact(data, ('grant',))
        return batch_export.redeem(batch_id, data['grant'])
    return _reply(run)


"""
Views for DICOM Query/Retrieve functionality.
"""

import json
import logging
import os
import uuid

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.http import JsonResponse
from django.views.decorators.http import require_http_methods
from django.db.models import Q

from .models import (
    DicomConnectionTest,
    DicomPushJob,
    DicomSelfTest,
    RemoteDicomNode,
    DicomQuery,
    DicomQueryResult,
    DicomRetrieveJob
)
from .forms_qr import RemoteDicomNodeForm, DicomQueryForm
from dicom_handler.utils.safe_paths import validate_stored_path

logger = logging.getLogger(__name__)


# ============================================================================
# Remote Node Management Views
# ============================================================================

@login_required
def remote_nodes_list(request):
    """List all remote DICOM nodes."""
    nodes = RemoteDicomNode.objects.all()
    
    context = {
        'nodes': nodes,
        'page_title': 'Remote DICOM Nodes',
    }
    return render(request, 'dicom_server/qr/remote_nodes_list.html', context)


@login_required
def remote_node_add(request):
    """Add a new remote DICOM node."""
    if request.method == 'POST':
        form = RemoteDicomNodeForm(request.POST)
        if form.is_valid():
            node = form.save()
            messages.success(request, f'Remote node "{node.name}" added successfully.')
            return redirect('dicom_server:remote_nodes_list')
    else:
        # Get local DICOM server AE title to use as default move destination
        from .models import DicomServerConfig
        config = DicomServerConfig.objects.get_or_create(pk=1)[0]
        form = RemoteDicomNodeForm(initial={'move_destination_ae': config.ae_title})
    
    # Check if any primary export destination exists
    has_primary_export_node = RemoteDicomNode.objects.filter(
        is_primary_export_destination=True,
        is_active=True
    ).exists()
    
    context = {
        'form': form,
        'page_title': 'Add Remote DICOM Node',
        'action': 'Add',
        'has_primary_export_node': has_primary_export_node,
    }
    return render(request, 'dicom_server/qr/remote_node_form.html', context)


@login_required
def remote_node_edit(request, node_id):
    """Edit an existing remote DICOM node."""
    node = get_object_or_404(RemoteDicomNode, pk=node_id)
    
    if request.method == 'POST':
        form = RemoteDicomNodeForm(request.POST, instance=node)
        if form.is_valid():
            node = form.save()
            messages.success(request, f'Remote node "{node.name}" updated successfully.')
            return redirect('dicom_server:remote_nodes_list')
    else:
        form = RemoteDicomNodeForm(instance=node)
    
    # Check if any OTHER primary export destination exists (excluding current node).
    # The template JS separately handles the case where this node is currently
    # primary (initial load) without needing the flag forced to true.
    has_primary_export_node = RemoteDicomNode.objects.filter(
        is_primary_export_destination=True,
        is_active=True
    ).exclude(pk=node_id).exists()

    context = {
        'form': form,
        'node': node,
        'page_title': f'Edit {node.name}',
        'action': 'Update',
        'has_primary_export_node': has_primary_export_node,
    }
    return render(request, 'dicom_server/qr/remote_node_form.html', context)


@login_required
def remote_node_delete(request, node_id):
    """Delete a remote DICOM node."""
    node = get_object_or_404(RemoteDicomNode, pk=node_id)
    
    if request.method == 'POST':
        node_name = node.name
        node.delete()
        messages.success(request, f'Remote node "{node_name}" deleted successfully.')
        return redirect('dicom_server:remote_nodes_list')
    
    context = {
        'node': node,
        'page_title': f'Delete {node.name}',
    }
    return render(request, 'dicom_server/qr/remote_node_confirm_delete.html', context)


@login_required
@require_http_methods(["POST"])
def remote_node_test(request, node_id):
    """Queue a connection test (C-ECHO) for a remote DICOM node.

    The web thread only creates the row; the standalone DICOM service
    poller claims and executes it. The UI polls `connection_test_status`
    for the outcome.
    """
    node = get_object_or_404(RemoteDicomNode, pk=node_id)
    
    test = DicomConnectionTest.objects.create(node=node)
    
    return JsonResponse({
        'success': True,
        'test_id': str(test.pk),
        'status': test.status,
        'message': 'Connection test queued',
    })


@login_required
def connection_test_status(request, test_id):
    """Get status of a queued connection test (AJAX polling)."""
    test = get_object_or_404(DicomConnectionTest, pk=test_id)
    
    return JsonResponse({
        'status': test.status,
        'message': test.message,
        'checked_at': test.checked_at.isoformat() if test.checked_at else None,
    })


@login_required
@require_http_methods(["POST"])
def liveness_test_run(request):
    """Queue the on-demand DICOM liveness test: one local C-STORE self-test
    plus, for each configured remote node, a C-ECHO.

    The web thread only creates the job rows; the standalone DICOM service
    poller (in the SCP container) claims and executes them. Nothing runs on a
    schedule — this is triggered only by an explicit request. The UI polls
    ``selftest_status`` and ``connection_test_status`` for the outcomes.
    """
    selftest = DicomSelfTest.objects.create()

    connection_tests = []
    for node in RemoteDicomNode.objects.filter(
        host__gt='', outgoing_ae_title__gt=''
    ):
        connection_tests.append(DicomConnectionTest.objects.create(node=node))

    return JsonResponse({
        'success': True,
        'selftest_id': str(selftest.pk),
        'connection_test_ids': [str(t.pk) for t in connection_tests],
        'message': 'Liveness test queued',
    })


@login_required
def selftest_status(request, test_id):
    """Get status of a queued local C-STORE self-test (AJAX polling)."""
    test = get_object_or_404(DicomSelfTest, pk=test_id)
    return JsonResponse({
        'status': test.status,
        'message': test.message,
        'error': test.error,
        'latency_ms': test.latency_ms,
        'checked_at': test.checked_at.isoformat() if test.checked_at else None,
    })


# ============================================================================
# Query Views
# ============================================================================

@login_required
def query_interface(request):
    """Main query interface."""
    nodes = RemoteDicomNode.objects.filter(is_active=True, supports_c_find=True)
    
    if not nodes.exists():
        messages.warning(request, 'No active remote nodes configured. Please add a remote node first.')
        return redirect('dicom_server:remote_nodes_list')
    
    # Preselect node: ?remote_node=<id> (per-row Query button) > session > first
    selected_node = None
    get_node_id = request.GET.get('remote_node')
    if get_node_id:
        selected_node = RemoteDicomNode.objects.filter(
            pk=get_node_id, is_active=True, supports_c_find=True
        ).first()
    if selected_node is None:
        selected_node_id = request.session.get('selected_node_id')
        if selected_node_id:
            try:
                selected_node = RemoteDicomNode.objects.get(pk=selected_node_id)
            except RemoteDicomNode.DoesNotExist:
                selected_node = None
    if selected_node is None:
        selected_node = nodes.first()
    if selected_node is not None:
        request.session['selected_node_id'] = selected_node.id
    
    if request.method == 'POST':
        form = DicomQueryForm(request.POST)
        node_id = request.POST.get('remote_node')
        
        if node_id:
            try:
                selected_node = RemoteDicomNode.objects.get(pk=node_id)
                request.session['selected_node_id'] = selected_node.id
            except RemoteDicomNode.DoesNotExist:
                pass
        
        if form.is_valid():
            query_level = form.cleaned_data['query_level']
            query_params = form.get_query_params()
            
            # The web thread only creates the job row; the standalone DICOM
            # service poller claims it and runs the C-FIND (§4.4 job-row
            # contract). The results page polls `query_status` until done.
            query_obj = DicomQuery.objects.create(
                query_id=uuid.uuid4(),
                remote_node=selected_node,
                query_level=query_level,
                query_parameters=query_params,
                initiated_by=request.user,
                status='pending',
            )
            
            messages.info(
                request,
                f'Query queued on {selected_node.name} — waiting for the DICOM service to run it…'
            )
            return redirect('dicom_server:query_results', query_id=query_obj.query_id)
    else:
        form = DicomQueryForm()
    
    context = {
        'form': form,
        'nodes': nodes,
        'selected_node': selected_node,
        'page_title': 'DICOM Query',
    }
    return render(request, 'dicom_server/qr/query_interface.html', context)


@login_required
def query_results(request, query_id):
    """Display query results, with search/filter scoped to this query."""
    query = get_object_or_404(DicomQuery, query_id=query_id)
    results = query.results.all()

    # ---- Search / filter (search one or many of this query's results) ----
    get = request.GET
    q = (get.get('q') or '').strip()
    modality = (get.get('modality') or '').strip()
    date_from = (get.get('date_from') or '').strip()
    date_to = (get.get('date_to') or '').strip()
    if q:
        from django.db.models import Q
        results = results.filter(
            Q(patient_name__icontains=q)
            | Q(patient_id__icontains=q)
            | Q(study_description__icontains=q)
            | Q(series_description__icontains=q)
            | Q(modality__icontains=q)
        )
    if modality:
        results = results.filter(modality=modality)
    for param, lookup in ((date_from, 'study_date__gte'), (date_to, 'study_date__lte')):
        if param:
            from django.utils.dateparse import parse_date
            d = parse_date(param)
            if d:
                results = results.filter(**{lookup: d})

    # Pagination (filter params are preserved in the page links)
    from django.core.paginator import Paginator
    paginator = Paginator(results, 50)  # Show 50 results per page
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    params = get.copy()
    params.pop('page', None)

    context = {
        'query': query,
        'results': page_obj,
        'filters': {'q': q, 'modality': modality,
                    'date_from': date_from, 'date_to': date_to},
        'modality_choices': list(dict.fromkeys(
            m for m in query.results.values_list('modality', flat=True).distinct()
            if m
        )),
        'preserve_query': params.urlencode(),
        'page_title': f'Query Results - {query.remote_node.name}',
    }
    return render(request, 'dicom_server/qr/query_results.html', context)


@login_required
def query_status(request, query_id):
    """Get status of a queued query (AJAX polling).

    The standalone DICOM service poller executes the row and writes the
    terminal status; this endpoint only reads it.
    """
    query = get_object_or_404(DicomQuery, query_id=query_id)
    
    return JsonResponse({
        'status': query.status,
        'results_count': query.results_count,
        'error_message': query.error_message,
        'duration_seconds': query.duration_seconds,
        'completed_at': query.completed_at.isoformat() if query.completed_at else None,
    })


@login_required
def query_history(request):
    """Display query history."""
    queries = DicomQuery.objects.filter(initiated_by=request.user).select_related('remote_node')
    
    # Filter by status if provided
    status_filter = request.GET.get('status')
    if status_filter:
        queries = queries.filter(status=status_filter)
    
    # Pagination
    from django.core.paginator import Paginator
    paginator = Paginator(queries, 20)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
    
    context = {
        'queries': page_obj,
        'status_filter': status_filter,
        'page_title': 'Query History',
    }
    return render(request, 'dicom_server/qr/query_history.html', context)


# ============================================================================
# Retrieve Views
# ============================================================================

@login_required
@require_http_methods(["POST"])
def retrieve_study(request, result_id):
    """Initiate retrieve operation for a study.

    Creates the DicomRetrieveJob row (pending) and returns the job id
    immediately; the standalone DICOM service poller claims and executes
    it. The UI polls `retrieve_job_status` for progress.
    """
    result = get_object_or_404(DicomQueryResult, pk=result_id)
    
    try:
        remote_node = result.query.remote_node
        
        # Determine retrieve method
        if remote_node.supports_c_move:
            retrieve_method = 'move'
        elif remote_node.supports_c_get:
            retrieve_method = 'get'
        else:
            return JsonResponse({
                'success': False,
                'message': 'Remote node does not support retrieve operations'
            }, status=400)
        
        job = DicomRetrieveJob.objects.create(
            job_id=uuid.uuid4(),
            remote_node=remote_node,
            retrieve_method='C-MOVE' if retrieve_method == 'move' else 'C-GET',
            retrieve_level='STUDY',
            study_instance_uid=result.study_instance_uid,
            series_instance_uid=result.series_instance_uid or '',
            query_result=result,
            initiated_by=request.user,
            status='pending',
        )
        
        return JsonResponse({
            'success': True,
            'message': f'Retrieve job queued ({job.retrieve_method})',
            'job_id': str(job.job_id)
        })
        
    except Exception as e:
        logger.error(f"Retrieve job creation failed: {str(e)}")
        return JsonResponse({
            'success': False,
            'message': 'An error occurred while queuing the retrieve operation'
        }, status=500)


@login_required
@require_http_methods(["POST"])
def retrieve_series(request, result_id):
    """Initiate retrieve operation for a series.

    Creates the DicomRetrieveJob row (pending) and returns the job id
    immediately; the standalone DICOM service poller claims and executes
    it. The UI polls `retrieve_job_status` for progress.
    """
    result = get_object_or_404(DicomQueryResult, pk=result_id)
    
    if not result.series_instance_uid:
        return JsonResponse({
            'success': False,
            'message': 'Series UID not available'
        }, status=400)
    
    try:
        remote_node = result.query.remote_node
        
        # Determine retrieve method
        if remote_node.supports_c_move:
            retrieve_method = 'move'
        elif remote_node.supports_c_get:
            retrieve_method = 'get'
        else:
            return JsonResponse({
                'success': False,
                'message': 'Remote node does not support retrieve operations'
            }, status=400)
        
        job = DicomRetrieveJob.objects.create(
            job_id=uuid.uuid4(),
            remote_node=remote_node,
            retrieve_method='C-MOVE' if retrieve_method == 'move' else 'C-GET',
            retrieve_level='SERIES',
            study_instance_uid=result.study_instance_uid,
            series_instance_uid=result.series_instance_uid,
            query_result=result,
            initiated_by=request.user,
            status='pending',
        )
        
        return JsonResponse({
            'success': True,
            'message': f'Retrieve job queued ({job.retrieve_method})',
            'job_id': str(job.job_id)
        })
        
    except Exception as e:
        logger.error(f"Retrieve job creation failed: {str(e)}")
        return JsonResponse({
            'success': False,
            'message': 'An error occurred while queuing the retrieve operation'
        }, status=500)


@login_required
@require_http_methods(["POST"])
def retrieve_bulk(request):
    """Queue one retrieve job per selected result (bulk selection on the
    query results page).

    POST JSON: {"query_id": ..., "level": "study"|"series",
                "result_ids": [id, ...]}
    One DicomRetrieveJob per result (so each row keeps its own progress in
    the Retrieve Jobs list); results that already have an open job, or that
    lack a UID at the requested level, are skipped and counted.
    """
    try:
        payload = json.loads(request.body)
    except (ValueError, TypeError):
        return JsonResponse({'success': False, 'message': 'Invalid JSON body'}, status=400)

    level = payload.get('level')
    if level not in ('study', 'series'):
        return JsonResponse(
            {'success': False, 'message': "'level' must be 'study' or 'series'"},
            status=400)
    ids = payload.get('result_ids') or []
    if not isinstance(ids, list) or not ids:
        return JsonResponse({'success': False, 'message': 'No results selected'}, status=400)
    if len(ids) > 100:
        return JsonResponse(
            {'success': False, 'message': 'Select at most 100 results at once'},
            status=400)

    query = get_object_or_404(DicomQuery, query_id=payload.get('query_id'))
    node = query.remote_node
    if node.supports_c_move:
        method = 'C-MOVE'
    elif node.supports_c_get:
        method = 'C-GET'
    else:
        return JsonResponse(
            {'success': False,
             'message': 'Remote node does not support retrieve operations'},
            status=400)

    results = list(query.results.filter(pk__in=ids).distinct())
    jobs, skipped = [], 0
    for r in results:
        if level == 'study':
            if not r.study_instance_uid:
                skipped += 1
                continue
            series_uid = ''
            retrieve_level = 'STUDY'
        else:
            if not r.series_instance_uid:
                skipped += 1
                continue
            series_uid = r.series_instance_uid
            retrieve_level = 'SERIES'
        # Never queue a second job while one is still open for this result
        if DicomRetrieveJob.objects.filter(
                query_result=r, status__in=['pending', 'in_progress']).exists():
            skipped += 1
            continue
        jobs.append(DicomRetrieveJob.objects.create(
            job_id=uuid.uuid4(),
            remote_node=node,
            retrieve_method=method,
            retrieve_level=retrieve_level,
            study_instance_uid=r.study_instance_uid,
            series_instance_uid=series_uid,
            query_result=r,
            initiated_by=request.user,
            status='pending',
        ))

    logger.info(
        f"Bulk retrieve: queued {len(jobs)} {method} job(s) for query "
        f"{query.query_id} ({level} level, {skipped} skipped)"
    )
    return JsonResponse({
        'success': True,
        'job_ids': [str(j.job_id) for j in jobs],
        'queued': len(jobs),
        'skipped': skipped,
    })


@login_required
def retrieve_jobs(request):
    """Display retrieve job history."""
    jobs = DicomRetrieveJob.objects.filter(initiated_by=request.user).select_related('remote_node')
    
    # Filter by status if provided
    status_filter = request.GET.get('status')
    if status_filter:
        jobs = jobs.filter(status=status_filter)
    
    # Pagination
    from django.core.paginator import Paginator
    paginator = Paginator(jobs, 20)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
    
    context = {
        'jobs': page_obj,
        'status_filter': status_filter,
        'page_title': 'Retrieve Jobs',
    }
    return render(request, 'dicom_server/qr/retrieve_jobs.html', context)


@login_required
def retrieve_job_status(request, job_id):
    """Get status of a retrieve job (AJAX)."""
    job = get_object_or_404(DicomRetrieveJob, job_id=job_id)
    
    return JsonResponse({
        'status': job.status,
        'progress_percent': job.progress_percent,
        'total_instances': job.total_instances,
        'completed_instances': job.completed_instances,
        'failed_instances': job.failed_instances,
        'error_message': job.error_message,
    })


# ============================================================================
# C-STORE Push Views
# ============================================================================

@login_required
def cstore_push_interface(request, node_id):
    """Interface for selecting series to send to a remote node."""
    from dicom_handler.models import DICOMSeries
    
    node = get_object_or_404(RemoteDicomNode, pk=node_id)
    
    # Get all available series
    series_list = DICOMSeries.objects.select_related(
        'study__patient'
    ).filter(
        series_processsing_status__in=['Completed', 'RT Structure Exported']
    ).order_by('-created_at')
    
    # Apply filters if provided
    patient_id = request.GET.get('patient_id')
    study_uid = request.GET.get('study_uid')
    
    if patient_id:
        series_list = series_list.filter(study__patient__patient_id__icontains=patient_id)
    if study_uid:
        series_list = series_list.filter(study__study_instance_uid__icontains=study_uid)
    
    # Pagination
    from django.core.paginator import Paginator
    paginator = Paginator(series_list, 20)
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)
    
    context = {
        'node': node,
        'series_list': page_obj,
        'patient_id': patient_id,
        'study_uid': study_uid,
        'page_title': f'Send Files to {node.name}',
    }
    return render(request, 'dicom_server/qr/cstore_push_interface.html', context)


@login_required
@require_http_methods(["POST"])
def cstore_push_send(request, node_id):
    """Queue a C-STORE push to a remote node.

    Validates the selection (files must exist on the shared volume so the
    DICOM service container can read them), then creates a DicomPushJob row
    and returns its id immediately. The standalone DICOM service poller
    claims and executes the push; the UI polls `push_job_status`.
    """
    from dicom_handler.models import DICOMSeries, DICOMInstance, RTStructureFileImport
    
    node = get_object_or_404(RemoteDicomNode, pk=node_id)
    
    try:
        # Get request data
        data = json.loads(request.body)
        
        # Check if this is a selective export (new format) or full series export (old format)
        if 'selections' in data:
            # Selective export - resolve image + RT structure selections to file paths
            selections = data.get('selections', [])
            if not selections:
                return JsonResponse({
                    'success': False,
                    'message': 'No selections provided'
                }, status=400)
            
            file_paths = []
            
            for selection in selections:
                series_uid = selection.get('series_uid')
                include_images = selection.get('include_images', False)
                include_rtstruct = selection.get('include_rtstruct', False)
                
                try:
                    series = DICOMSeries.objects.get(series_instance_uid=series_uid)
                    
                    # Add images if requested
                    if include_images:
                        instances = DICOMInstance.objects.filter(series_instance_uid=series)
                        for instance in instances:
                            safe_path = validate_stored_path(instance.instance_path)
                            if safe_path and os.path.exists(safe_path):
                                file_paths.append(safe_path)
                    
                    # Add RT structures if requested
                    if include_rtstruct:
                        rt_structs = RTStructureFileImport.objects.filter(
                            deidentified_series_instance_uid=series,
                            reidentified_rt_structure_file_path__isnull=False
                        )
                        for rt_struct in rt_structs:
                            if rt_struct.reidentified_rt_structure_file_path and \
                               os.path.exists(rt_struct.reidentified_rt_structure_file_path):
                                file_paths.append(rt_struct.reidentified_rt_structure_file_path)
                
                except DICOMSeries.DoesNotExist:
                    logger.warning(f"Series not found: {series_uid}")
                    continue
            
            if not file_paths:
                return JsonResponse({
                    'success': False,
                    'message': 'No files found for selected items'
                }, status=400)
            
            job = DicomPushJob.objects.create(
                remote_node=node,
                selected_file_paths=file_paths,
                initiated_by=request.user,
                status='pending',
            )
            
        else:
            # Full series export (old format) — the poller resolves the
            # series to files at execution time.
            series_uids = data.get('series_uids', [])
            
            if not series_uids:
                return JsonResponse({
                    'success': False,
                    'message': 'No series selected'
                }, status=400)
            
            job = DicomPushJob.objects.create(
                remote_node=node,
                series_uids=series_uids,
                include_rtstruct=bool(data.get('include_rtstruct', True)),
                initiated_by=request.user,
                status='pending',
            )
        
        return JsonResponse({
            'success': True,
            'job_id': str(job.job_id),
            'message': f'Push job queued to {node.name}',
        })
        
    except json.JSONDecodeError:
        return JsonResponse({
            'success': False,
            'message': 'Invalid request data'
        }, status=400)
    except Exception as e:
        logger.error(f"C-STORE push job creation failed: {str(e)}")
        return JsonResponse({
            'success': False,
            'message': 'An error occurred while queuing the C-STORE push'
        }, status=500)


@login_required
def push_job_status(request, job_id):
    """Get status of a C-STORE push job (AJAX polling)."""
    job = get_object_or_404(DicomPushJob, job_id=job_id)
    
    return JsonResponse({
        'status': job.status,
        'progress_percent': job.progress_percent,
        'total_files': job.total_files,
        'sent_files': job.sent_files,
        'failed_files': job.failed_files,
        'error_message': job.error_message,
    })


@login_required
@require_http_methods(["POST"])
def cstore_test_connection(request, node_id):
    """Test C-STORE connection to a remote node."""
    from .cstore_push_service import test_cstore_connection
    
    node = get_object_or_404(RemoteDicomNode, pk=node_id)
    
    try:
        result = test_cstore_connection(node)
        
        return JsonResponse({
            'success': result['success'],
            'message': result['message'],
            'last_connection': node.last_successful_connection.isoformat() if node.last_successful_connection else None
        })
    except Exception as e:
        logger.error(f"Error testing C-STORE connection to {node.name}: {str(e)}")
        return JsonResponse({
            'success': False,
            'message': 'An error occurred while testing C-STORE connection'
        }, status=500)

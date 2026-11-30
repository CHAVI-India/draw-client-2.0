from django.shortcuts import render


def help_index(request):
    """Placeholder landing page; real implementation in Task 4."""
    return render(request, "help_center/index.html")

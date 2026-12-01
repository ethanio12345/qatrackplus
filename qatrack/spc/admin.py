from django.contrib import admin

from qatrack.spc import models

admin.site.register(models.SpcSeries)
admin.site.register(models.SpcPoint)
admin.site.register(models.SpcSegment)
admin.site.register(models.SpcEvent)
admin.site.register(models.SpcSignal)
admin.site.register(models.SpcForecast)
admin.site.register(models.FleetStat)

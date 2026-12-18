# The engine as NVIDIA builds it (tagged auto-ontology:base by setup.py), with one converter fix.
FROM auto-ontology:base
USER root
COPY patch_converter.py /tmp/patch_converter.py
RUN python /tmp/patch_converter.py && rm /tmp/patch_converter.py
USER auto_ontology

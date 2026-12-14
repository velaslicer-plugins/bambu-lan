# cert

`printer.cer` and `slicer_base64.cer` are copied unchanged from OrcaSlicer v2.5.0
(`resources/cert/`, commit 40ecc66f78ed72dc368e0c1ebe40d77f00cc8a19, AGPL-3.0 source tree).
They are public CA certificates. The Bambu network plug-in reads them from the folder given to
`bambu_network_set_cert_file` (OrcaSlicer `GUI_App.cpp:4209`); `printer.cer` is the CA used for the
TLS LAN MQTT connection to the printer.

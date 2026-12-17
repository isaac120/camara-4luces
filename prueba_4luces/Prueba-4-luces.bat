@echo off
rem Prueba de la camara del arma con 4 luces (programa aparte, no usa el simulador).
rem La placa tiene que tener el firmware firmware_esp32\camara_4luces y el simulador cerrado.
cd /d "%~dp0"
start "" "%~dp0..\python\pythonw.exe" "%~dp0prueba_4luces.py"

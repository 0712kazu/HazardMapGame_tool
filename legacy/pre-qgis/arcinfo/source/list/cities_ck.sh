cp cities_hdr.lst cities/g00000.lst
cd cities
cat *.lst > ../cities.csv
cd ..
perl cities_join.pl

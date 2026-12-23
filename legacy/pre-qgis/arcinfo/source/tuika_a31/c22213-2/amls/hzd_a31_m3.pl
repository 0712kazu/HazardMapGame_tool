open(IN,"../mesh3.lst") || die "Can't open ../mesh3.lst\n";
open(OUT,">tmp_m3.aml") || die "Can't open tmp_m3.aml\n";
while(<IN>){
	s/\s+$//;
	print OUT "&r hzd_a31_m3 $_\n";
}

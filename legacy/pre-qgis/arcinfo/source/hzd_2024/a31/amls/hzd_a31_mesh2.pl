open(IN,"tmp.lst") || die "Can' open tmp.lst\n";
open(OUT,">tmp.aml") || die "Can't open tmp.lst\n";
while(<IN>){
	s/\s+$//;
	print OUT "&r hzd_a31_mesh2 $_\n";
}
close(IN);
close(OUT);

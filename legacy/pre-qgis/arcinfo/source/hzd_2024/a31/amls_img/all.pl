open(IN,"mesh2.lst") || die "Can't open mesh2.lst\n";
open(OUT,">all.aml") || die "Can't open all.aml\n";
while(<IN>){
	s/\s+$//;
	$mmm=substr($_,0,4);
	$mesh1{$mmm}=1;
}
foreach $key (sort(keys(%mesh1))){
	print OUT "&r hzd_a31_img $key\n";
}

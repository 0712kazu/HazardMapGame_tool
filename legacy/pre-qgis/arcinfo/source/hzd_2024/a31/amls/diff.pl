open(LST,"gens.lst") || die "Can't open gens.lst\n";
open(LOG,"hzd_a31.log") || die "Can't open hzd_31.log\n";
open(OUT,">gens_unf.lst") || die "Can't open gens_unf.lst";
while(<LST>){
	s/\s+$//;
	$line{$_}=1;
}
close(LST);
while(<LOG>){
	s/\s+$//;
	$line{$_}=$line{$_}+2;
}
close(LOG);
foreach $key (sort(keys(%line))){
	if($line{$key} == 1){
		print OUT "$key\n";
	}
	if($line{$key} == 2){
		print "$key ?\n";
	}
}
close(OUT);

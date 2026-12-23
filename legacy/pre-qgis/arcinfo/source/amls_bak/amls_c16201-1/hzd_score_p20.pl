$type=p20;
$inf=sprintf("hzd_%s.dat",$type);
$outf=sprintf("hzd_%s.csv",$type);
open(ID,"hzd_id.dat") || die "Can't open hzd_id.dat\n";
open(OUT,">$outf") || die "Can't open $outf";
while(<ID>){
	s/\s+$//;
	$all_id{$_}=1;
}
close(ID);

if(-e $inf){
	open(IN,"$inf") || die "Can' open $inf\n";
	while(<IN>){
		s/\s+$//;
		@fld=split(/,/,$_);
		$count{$_}=$count{$_}+1;
	}
	close(IN);
	print "@count";
}

foreach $key (sort{$a<=>$b}(keys(%all_id))){
	$vvv=$count{$key}+0;
	print OUT "$key,$vvv\n";
}

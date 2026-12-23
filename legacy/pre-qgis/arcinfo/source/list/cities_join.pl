open(IN,"cities.csv") || die "Can't open cities.csv\n";
open(TBL,"cities_ck.tbl") || die "Can't open cities_ck.tbl\n";
open(MAX,"maxid.csv") || die "Can't open maxid.csv\n";
open(OUT,">cities_ck.csv") || die "Can't open cities_ck.csv\n";
$hed1=<IN>;
while(<IN>){
	s/\s+$//;
	@fld=split(/,/,$_,-1);
	$sss=int($fld[1]+0.5);
	$scale{$fld[0]}=$sss;
	$type{$fld[0]}=$fld[2];
}
while(<MAX>){
	s/\s+$//;
	@fld=split(/,/,$_,-1);
	$max{$fld[0]}=$fld[1];
}
$hed2=<TBL>;
$hed2=~s/\s+$//;
$hed3=sprintf("%s,縮尺,行政タイプ,MAXID",$hed2);
print OUT "$hed3\n";
while(<TBL>){
	s/\s+$//;
	@fld=split(/,/,$_,-1);
	print OUT "$_,$scale{$fld[1]},$type{$fld[1]},$max{$fld[1]}\n";
}
